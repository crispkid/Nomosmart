"""Shared synchronous HTTP transport for AI provider JSON calls (CHG-424 D424-08 / OPT424-019).

Chat/Judge (non-streaming) and Embedding requests previously opened a new urllib connection,
including a TLS handshake, for every call. They now share one httpx client per process and TLS
verification mode, so keep-alive connections are reused. Redirects are never followed: a 3xx
answer is a provider rejection like any other non-2xx status. Environment proxy settings stay in
effect, as with urllib.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import random
import ssl
import threading
import time
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

import httpx

from app.core.dependency_log import AI_MODEL, report_failure, report_status

logger = logging.getLogger(__name__)


class ProviderRejectedError(Exception):
    """The provider answered with a non-2xx status (including 3xx, which is not followed)."""

    def __init__(self, status_code: int, retry_after: float | None = None) -> None:
        super().__init__(f"provider returned HTTP {status_code}")
        self.status_code = status_code
        self.retry_after = retry_after


# CHG-529 RLRETRY529-003: too many requests (429), unavailable (503) and overloaded (529) are retried.
RETRYABLE_STATUSES = frozenset({429, 503, 529})
RETRY_CONFIG_KEYS = ("retry_max_attempts", "retry_max_wait_seconds")
RETRY_MODEL_TYPES = frozenset({"Tagging", "OCR", "Embedding"})


@dataclass(frozen=True)
class RetryPolicy:
    """How a call in CHG-529 scope waits and resends after a retryable rejection."""
    max_retries: int
    max_wait_seconds: float
    model_id: str = ""
    purpose: str = ""
    statuses: frozenset[int] = RETRYABLE_STATUSES

    def wait_before(self, retry: int, status_code: int, retry_after: float | None) -> float | None:
        """Seconds to wait before resend number `retry` (1-based), or None to give up with the error."""
        if status_code not in self.statuses or retry > self.max_retries:
            return None
        if retry_after is not None:  # the provider's own answer; longer than allowed means give up now
            return retry_after if retry_after <= self.max_wait_seconds else None
        return min(self.max_wait_seconds, 2 ** (retry - 1) * random.uniform(0.5, 1.5))  # noqa: S311 - jitter, not security

    def log_retry(self, *, status_code: int, retry: int, wait: float) -> None:
        # RLRETRY529-005: identifiers and timing only; never content, prompts or keys.
        logger.warning("provider_retry model_id=%s purpose=%s status=%s retry=%s wait_seconds=%.2f",
                       self.model_id, self.purpose, status_code, retry, wait)


@dataclass
class RetryOutcome:
    """Requests actually sent for one call (the usage record's attempt_number), and how many of the answers that were
    retried were 5xx: the provider may have processed (and charged for) those requests (CHG-529 RLRETRY529-007)."""
    attempts: int = 0
    unconfirmed: int = 0

    def note_retry(self, status_code: int) -> None:
        if status_code >= 500:
            self.unconfirmed += 1


_RETRY: ContextVar[tuple[RetryPolicy | None, RetryOutcome] | None] = ContextVar("provider_retry", default=None)


def current_retry() -> tuple[RetryPolicy | None, RetryOutcome | None]:
    """The retry policy and request counter of the enclosing `provider_retry` block, for other transports (OCR)."""
    state = _RETRY.get()
    return state if state is not None else (None, None)


@contextmanager
def provider_retry(policy: RetryPolicy | None) -> Iterator[RetryOutcome]:
    """Calls to post_provider_json inside this block use `policy` (None: no retry) and count their requests."""
    outcome = RetryOutcome()
    token = _RETRY.set((policy, outcome))
    try:
        yield outcome
    finally:
        _RETRY.reset(token)


def retry_policy_for(model: object, settings: object, purpose: str) -> RetryPolicy | None:
    """RLRETRY529-002: the model's own retry values first, each falling back to the system setting."""
    config = getattr(model, "config", None)
    config = config if isinstance(config, dict) else {}
    retries = config.get("retry_max_attempts")
    wait = config.get("retry_max_wait_seconds")
    retries = int(retries) if _bounded_int(retries, 0, 10) else int(getattr(settings, "provider_retry_max_attempts", 0))
    wait = int(wait) if _bounded_int(wait, 1, 120) else int(getattr(settings, "provider_retry_max_wait_seconds", 30))
    if retries <= 0:
        return None
    return RetryPolicy(max_retries=retries, max_wait_seconds=float(wait), model_id=str(getattr(model, "id", "")), purpose=purpose)


def _bounded_int(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def validate_retry_config(model_type: str, config: object) -> str | None:
    """The first invalid retry key of a model config as `config.<key>`, or None (RLRETRY529-002)."""
    if not isinstance(config, dict):
        return None
    for key, (low, high) in zip(RETRY_CONFIG_KEYS, ((0, 10), (1, 120))):
        if key in config and (model_type not in RETRY_MODEL_TYPES or not _bounded_int(config[key], low, high)):
            return f"config.{key}"
    return None


def parse_retry_after(value: str | None) -> float | None:
    """Seconds from a Retry-After header: a number of seconds or an HTTP date; None when absent or invalid."""
    if not value:
        return None
    text = value.strip()
    if text.isdecimal():
        return float(int(text))
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class ProviderUnavailableError(Exception):
    """The provider could not be reached, timed out or returned a body that is not JSON."""


_CLIENT_LOCK = threading.Lock()
_CLIENTS: dict[tuple[int, bool], httpx.Client] = {}


FALSE_WORDS = frozenset({"0", "false", "no", "off"})


def verify_tls_setting(config: object) -> bool:
    """A model's `verify_tls` flag, read the same way by every provider call (CHG-516 FIX516-005).

    Model config is free-form JSON: a boolean is used as is; text such as "false", "0", "no" or
    "off" turns verification off; a missing value keeps verification on."""
    value = config.get("verify_tls") if isinstance(config, dict) else None
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in FALSE_WORDS
    return bool(value)


def timeout_setting(value: object, *, default: int, maximum: int | None = None) -> int:
    """A configured timeout in seconds (CHG-520 PROBE520-001): free-form JSON, so a missing or non-numeric value
    uses the default instead of failing the request; at least 1 second, at most `maximum` when given."""
    try:
        seconds = default if value is None or value == "" else int(value)
    except (TypeError, ValueError):
        seconds = default
    seconds = max(1, seconds)
    return min(seconds, maximum) if maximum is not None else seconds


@functools.lru_cache(maxsize=2)
def _tls_verification(verify_tls: bool) -> ssl.SSLContext | bool:
    """CHG-575 PERF575-005: one TLS context per mode and process; the CA bundle is read once."""
    if not verify_tls:
        return ssl._create_unverified_context()  # noqa: S323 - operator-configured per model
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except (ImportError, OSError):
        return True


def provider_tls(verify: ssl.SSLContext | bool) -> ssl.SSLContext | bool:
    """TLS verification for a provider client that reads proxy settings from the environment (trust_env=True).

    An explicit context keeps the certificate bundle fixed, so only the proxy comes from the environment and an
    unrelated SSL_CERT_FILE never replaces the public CA bundle (CHG-535 RUNTIME535-001)."""
    return verify if isinstance(verify, ssl.SSLContext) else _tls_verification(verify)


def provider_client(verify_tls: bool) -> httpx.Client:
    """Process-wide client per TLS mode; keyed by process id so forked workers get their own pool."""
    key = (os.getpid(), verify_tls)
    with _CLIENT_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            client = httpx.Client(verify=_tls_verification(verify_tls), follow_redirects=False, trust_env=True)
            _CLIENTS[key] = client
        return client


_ASYNC_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[bool, httpx.AsyncClient]]" = weakref.WeakKeyDictionary()


def provider_async_client(verify_tls: bool) -> httpx.AsyncClient:
    """CHG-575 PERF575-005: one keep-alive async client per event loop and TLS mode.

    An async client belongs to the loop it was first used on, so the pool is kept per running loop
    (a worker that starts a new loop per task gets a new pool, and the old one goes with its loop).
    Timeouts are passed per request."""
    loop = asyncio.get_running_loop()
    clients = _ASYNC_CLIENTS.setdefault(loop, {})
    client = clients.get(verify_tls)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(verify=_tls_verification(verify_tls), trust_env=True, follow_redirects=False)
        clients[verify_tls] = client
    return client


_OPERATIONS = ("embed", "rerank")


def model_operation(url: str) -> str:
    """What the failure log calls a model request; the address itself can hold a key or a private name."""
    path = url.split("?", 1)[0].rsplit("/", 1)[-1].lower()
    return next((name for name in _OPERATIONS if name in path), "chat")


def post_provider_json(url: str, body: dict[str, Any], *, headers: dict[str, str] | None, timeout_seconds: float, verify_tls: bool) -> Any:
    """POST a JSON body and return the decoded JSON response, raising the two provider error types.

    Inside `provider_retry(policy)` a retryable rejection is resent after a wait, as the policy allows (CHG-529);
    elsewhere every call sends exactly one request, as before."""
    state = _RETRY.get()
    policy, outcome = state if state is not None else (None, None)
    retry = 0
    while True:
        if outcome is not None:
            outcome.attempts += 1
        try:
            return _post_once(url, body, headers=headers, timeout_seconds=timeout_seconds, verify_tls=verify_tls)
        except ProviderRejectedError as exc:
            wait = policy.wait_before(retry + 1, exc.status_code, exc.retry_after) if policy is not None else None
            if wait is None:
                raise
            retry += 1
            if outcome is not None:
                outcome.note_retry(exc.status_code)
            policy.log_retry(status_code=exc.status_code, retry=retry, wait=wait)
            time.sleep(wait)


def _post_once(url: str, body: dict[str, Any], *, headers: dict[str, str] | None, timeout_seconds: float, verify_tls: bool) -> Any:
    client = provider_client(verify_tls)
    try:
        response = client.post(
            url,
            content=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", **(headers or {})},
            timeout=timeout_seconds,
        )
    except (httpx.TransportError, TimeoutError, OSError) as exc:
        report_failure(AI_MODEL, model_operation(url), exc)
        raise ProviderUnavailableError(str(type(exc).__name__)) from exc
    if not response.is_success:
        report_status(AI_MODEL, model_operation(url), response.status_code, normal=frozenset())
        raise ProviderRejectedError(response.status_code, parse_retry_after(response.headers.get("Retry-After")))
    try:
        return json.loads(response.content.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        report_failure(AI_MODEL, model_operation(url), exc)
        raise ProviderUnavailableError("invalid_json") from exc
