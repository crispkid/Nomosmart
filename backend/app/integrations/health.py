from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
import threading

import httpx
from sqlalchemy import Engine, create_engine, text

from app.core.config import Settings, create_neo4j_driver
from app.core.readiness_diagnostics import ReadinessDiagnostics, run_check
from app.core.time_limits import within
from app.integrations import opensearch_client
from app.integrations.redis_ha import redis_client
from app.integrations.s3_storage import S3ObjectStorage
from app.services.identity_sync_jobs import identity_runtime_status


@dataclass(frozen=True)
class DependencyStatus:
    name: str
    healthy: bool
    detail: str

    @property
    def status(self) -> str:
        return "healthy" if self.healthy else "unavailable"


# CHG-535 PROBE535-001: readiness checks run every few seconds, so they reuse one small pool per process and
# database instead of opening (and disposing) new engines on every probe.
PROBE_TIMEOUT_SECONDS = 2
# READYLIMIT640-001: the limits above start after the name lookup, which has none, so each whole check has one too.
CHECK_TIMEOUT_SECONDS = 5
_PROBE_ENGINES: dict[tuple, Engine] = {}
_PROBE_DRIVERS: dict[tuple, object] = {}
_PROBE_LOCK = threading.Lock()


def probe_engine(settings: Settings) -> Engine:
    url = settings.database_url.get_secret_value()
    key = (os.getpid(), hashlib.sha256(url.encode("utf-8")).hexdigest())
    with _PROBE_LOCK:
        engine = _PROBE_ENGINES.get(key)
        if engine is None:
            engine = create_engine(url, pool_pre_ping=True, pool_size=1, max_overflow=1, pool_timeout=PROBE_TIMEOUT_SECONDS,
                                   connect_args={"connect_timeout": PROBE_TIMEOUT_SECONDS})
            _PROBE_ENGINES[key] = engine
        return engine


def probe_neo4j_driver(settings: Settings):
    credential = hashlib.sha256(settings.neo4j_password.get_secret_value().encode("utf-8")).hexdigest()
    key = (os.getpid(), settings.neo4j_uri, settings.neo4j_username.get_secret_value(), credential, settings.neo4j_ca_cert_path)
    with _PROBE_LOCK:
        driver = _PROBE_DRIVERS.get(key)
        if driver is None:
            driver = create_neo4j_driver(settings, connection_timeout=PROBE_TIMEOUT_SECONDS, connection_acquisition_timeout=PROBE_TIMEOUT_SECONDS,
                                         max_connection_pool_size=1, liveness_check_timeout=0)  # a connection from before a Neo4j restart is not used
            _PROBE_DRIVERS[key] = driver
        return driver


def _redis_status(name: str, settings: Settings, url: str) -> DependencyStatus:
    # Same mode switch as redis_client(): only redis_ha_mode == "sentinel" resolves the primary through Sentinel.
    if settings.redis_ha_mode == "sentinel":
        ready, not_ready = "sentinel_primary_ready", "sentinel_primary_not_ready"
    else:
        ready, not_ready = "standalone_ready", "standalone_not_ready"
    client = None
    try:
        client = redis_client(settings, url=url, socket_timeout=2)
        if client.ping() is not True:
            return DependencyStatus(name, False, not_ready)
        return DependencyStatus(name, True, ready)
    except Exception:
        return DependencyStatus(name, False, "unavailable")
    finally:
        if client is not None:
            client.close()


def _s3_status(settings: Settings) -> DependencyStatus:
    try:
        status = S3ObjectStorage(settings).bucket_status(settings.s3_bucket, timeout=PROBE_TIMEOUT_SECONDS)
        if status != "existing":
            return DependencyStatus("s3", False, "required_bucket_missing")
        return DependencyStatus("s3", True, "required_bucket_ready")
    except Exception:  # sanitized at this boundary
        return DependencyStatus("s3", False, "unavailable")


def _opensearch_status(settings: Settings) -> DependencyStatus:
    try:
        response = opensearch_client.client(settings).get(
            f"{settings.opensearch_url.rstrip('/')}/_cluster/health",
            auth=opensearch_client.service_auth(settings),
            timeout=PROBE_TIMEOUT_SECONDS,
        )
        if response.status_code >= 400:
            return DependencyStatus("opensearch", False, "cluster_health_rejected")
        payload = response.json()
        status = payload.get("status") if isinstance(payload, dict) else None
        if status not in {"green", "yellow"}:
            return DependencyStatus("opensearch", False, "cluster_not_ready")
        return DependencyStatus("opensearch", True, "cluster_ready")
    except (httpx.HTTPError, json.JSONDecodeError, ValueError):
        return DependencyStatus("opensearch", False, "unavailable")


def _neo4j_status(settings: Settings) -> DependencyStatus:
    try:
        with probe_neo4j_driver(settings).session(database=settings.neo4j_database) as session:
            record = session.run("RETURN 1 AS ready").single()
        if record is None or record.get("ready") != 1:
            return DependencyStatus("neo4j", False, "query_not_ready")
        return DependencyStatus("neo4j", True, "query_ready")
    except Exception:  # sanitized at this boundary
        return DependencyStatus("neo4j", False, "unavailable")


def _authentication_status(settings: Settings) -> DependencyStatus:
    from app.deployment.protocol_status import configuration_status
    try:
        mode = configuration_status(settings)
        return DependencyStatus("authentication", True, mode + "_configured")
    except Exception as exc:
        from app.core.errors import AppError
        return DependencyStatus("authentication", False, exc.code if isinstance(exc, AppError) else "auth_configuration_unavailable")


def _worker_status(settings: Settings) -> DependencyStatus:
    runtime = identity_runtime_status(settings)
    return DependencyStatus(
        "celery_worker",
        bool(runtime["worker_available"]),
        "heartbeat_current" if runtime["worker_available"] else "heartbeat_missing",
    )


def _postgresql_status(settings: Settings) -> DependencyStatus:
    try:
        with probe_engine(settings).connect() as connection:
            connection.execute(text("SELECT 1"))
        return DependencyStatus("postgresql", True, "reachable")
    except Exception:  # sanitized at this boundary
        return DependencyStatus("postgresql", False, "unreachable")


def check_in_time(settings: Settings, name: str, callback: Callable[[], DependencyStatus]) -> DependencyStatus:
    try:
        return within(CHECK_TIMEOUT_SECONDS, ("readiness", name, id(settings)), callback)
    except TimeoutError:
        return DependencyStatus(name, False, "unavailable")


# READY544-001, GRAPHDOWN635-001: a backend without a Worker or without Neo4j still serves everything else, so the
# Kubernetes probe leaves both out; the full readiness reports them.
NOT_NEEDED_TO_SERVE = frozenset({"celery_worker", "neo4j"})


def check_dependencies(settings: Settings, *, recorder: ReadinessDiagnostics | None = None, serving: bool = False) -> list[DependencyStatus]:
    """`serving=True` is the readiness the Kubernetes probe uses."""
    checks = (
        ("postgresql", lambda: _postgresql_status(settings)),
        ("redis", lambda: _redis_status("redis", settings, settings.redis_url.get_secret_value())),
        ("celery_broker", lambda: _redis_status("celery_broker", settings, settings.celery_broker_url.get_secret_value())),
        ("s3", lambda: _s3_status(settings)),
        ("opensearch", lambda: _opensearch_status(settings)),
        ("neo4j", lambda: _neo4j_status(settings)),
        ("authentication", lambda: _authentication_status(settings)),
        ("celery_worker", lambda: _worker_status(settings)),
    )
    return [run_check(recorder, name, lambda name=name, callback=callback: check_in_time(settings, name, callback))
            for name, callback in checks if not serving or name not in NOT_NEEDED_TO_SERVE]
