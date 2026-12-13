"""Replica count of NomoSmart search indices (CHG-579 REPLICA579-001).

`OPENSEARCH_INDEX_REPLICAS` is `auto` (default) or a whole number. `auto` asks the cluster how many data nodes it has:
one node gets 0 replicas, because OpenSearch never places a replica on the node that holds the primary and the
cluster would stay yellow; two or more nodes get 1. New indices are created with this count, and Beat brings every
existing index under the configured prefix to the same count, so an upgrade turns a single-node cluster green
without any manual step.
"""
from __future__ import annotations

import json
import logging
import threading
import time

from app.core.config import Settings, get_settings
from app.integrations import opensearch_client

logger = logging.getLogger("nomosmart.index_replicas")

AUTO_CACHE_SECONDS = 60.0
_cache: dict[str, tuple[float, int]] = {}
_cache_lock = threading.Lock()


def _request(settings: Settings, method: str, path: str, payload: dict | None = None, *, allow_missing: bool = False) -> dict:
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    result = opensearch_client.request(settings, method, f"{settings.opensearch_url.rstrip('/')}{path}", body,
                                       errors=opensearch_client.STAGING_ERRORS, allow_missing=allow_missing, read_json=True,
                                       timeout=30)
    return result if isinstance(result, dict) else {}


def index_replica_count(settings: Settings | None = None) -> int:
    """Replicas for a new or existing index; `auto` reads the data-node count at most once a minute per cluster."""
    settings = settings or get_settings()
    configured = settings.opensearch_index_replicas
    if configured != "auto":
        return int(configured)
    key = settings.opensearch_url
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None and now - cached[0] < AUTO_CACHE_SECONDS:
        return cached[1]
    nodes = int(_request(settings, "GET", "/_cluster/health").get("number_of_data_nodes") or 0)
    replicas = 1 if nodes > 1 else 0
    with _cache_lock:
        _cache[key] = (now, replicas)
    return replicas


def align_index_replicas(settings: Settings | None = None, *, pattern: str | None = None) -> dict[str, list[str]]:
    """Set every prefixed index to the configured replica count; returns index names by outcome.

    `pattern` narrows the indices (it must start with the configured prefix); Beat uses every prefixed index."""
    settings = settings or get_settings()
    pattern = pattern or f"{settings.opensearch_index_prefix}*"
    if not pattern.startswith(settings.opensearch_index_prefix):
        raise ValueError("pattern must start with the configured index prefix")
    target = index_replica_count(settings)
    current = _request(settings, "GET", f"/{pattern}/_settings/index.number_of_replicas?expand_wildcards=open",
                       allow_missing=True)
    outcome: dict[str, list[str]] = {"changed": [], "current": []}
    for index, body in sorted(current.items()):
        value = (((body or {}).get("settings") or {}).get("index") or {}).get("number_of_replicas")
        if value is not None and int(value) == target:
            outcome["current"].append(index)
            continue
        _request(settings, "PUT", f"/{index}/_settings", {"index": {"number_of_replicas": target}})
        outcome["changed"].append(index)
    if outcome["changed"]:
        logger.info("index_replicas_aligned", extra={"changed": len(outcome["changed"]), "replicas": target})
    return outcome
