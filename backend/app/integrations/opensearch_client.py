"""The one HTTP path to OpenSearch (OSCLIENT538-001).

Every OpenSearch request of the application goes through this module:

- one TLS setting per process and OpenSearch TLS settings: the SSL context (``Settings.opensearch_ssl_context``) is
  built once and reused, instead of once per request;
- one keep-alive connection pool per process and OpenSearch TLS settings (an ``httpx.Client``), so consecutive
  requests reuse TCP and TLS connections. Keyed by process id so a forked worker never reuses its parent's sockets.

Errors keep the shape callers already handle: a non-2xx answer raises ``urllib.error.HTTPError`` (``.code`` is the
status) and a transport failure raises ``urllib.error.URLError`` (an ``OSError``). ``request`` adds the adapters'
JSON handling and maps both to the caller's ``AppError`` codes. Credentials are sent per request and never logged.
"""
from __future__ import annotations

import http.client
import io
import json
import os
import re
import ssl
import threading
import urllib.error
from base64 import b64encode
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import httpx

from app.core.config import Settings
from app.core.dependency_log import NORMAL_ANSWERS, OPENSEARCH, report_failure, report_status
from app.core.errors import AppError

_LOCK = threading.Lock()
_TLS: dict[tuple, ssl.SSLContext | None] = {}
_CLIENTS: dict[tuple, httpx.Client] = {}
_ERROR_BODY_LIMIT = 64 * 1024
_DRAIN_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class OpenSearchErrors:
    """The AppError codes one caller family reports for a refused request and for an unreachable endpoint."""

    failed: tuple[str, str, int]
    unavailable: tuple[str, str, int]


STAGING_ERRORS = OpenSearchErrors(
    ("opensearch_staging_write_failed", "OpenSearch staging write failed", 502),
    ("opensearch_staging_unavailable", "OpenSearch staging endpoint is unavailable", 503),
)
PUBLISHED_ERRORS = OpenSearchErrors(
    ("opensearch_published_write_failed", "OpenSearch published operation failed", 502),
    ("opensearch_published_unavailable", "OpenSearch published endpoint is unavailable", 503),
)


def _tls_key(settings: Settings) -> tuple:
    return os.getpid(), bool(settings.opensearch_verify_tls), settings.opensearch_ca_cert_path.strip()


def ssl_context(settings: Settings) -> ssl.SSLContext | None:
    """The OpenSearch SSL context for these settings, built once per process (None = system default trust)."""
    key = _tls_key(settings)
    with _LOCK:
        if key not in _TLS:
            _TLS[key] = settings.opensearch_ssl_context
        return _TLS[key]


def httpx_verify(settings: Settings) -> bool | ssl.SSLContext:
    """Same value as ``Settings.opensearch_httpx_verify``, from the cached SSL context."""
    return ssl_context(settings) or settings.opensearch_verify_tls


def client(settings: Settings) -> httpx.Client:
    """The shared keep-alive client for these settings. Callers must not close it."""
    key = _tls_key(settings)
    verify = httpx_verify(settings)
    with _LOCK:
        shared = _CLIENTS.get(key)
        if shared is None:
            shared = httpx.Client(verify=verify)
            _CLIENTS[key] = shared
        return shared


def service_auth(settings: Settings) -> tuple[str, str]:
    return settings.opensearch_username.get_secret_value(), settings.opensearch_password.get_secret_value()


def _headers(settings: Settings, content_type: str) -> dict[str, str]:
    headers = {"content-type": content_type}
    username, password = service_auth(settings)
    if username or password:
        token = b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        headers["authorization"] = f"Basic {token}"
    return headers


class Response:
    """A successful streamed answer; ``read(n)`` stops after n bytes like ``urllib``'s response."""

    def __init__(self, response: httpx.Response, operation: str) -> None:
        self._operation = operation
        self.status = response.status_code
        self.headers = response.headers
        self._parts = response.iter_bytes()
        self._buffer = bytearray()

    def read(self, size: int = -1) -> bytes:
        try:
            if size is None or size < 0:
                for part in self._parts:
                    self._buffer.extend(part)
                data, self._buffer = bytes(self._buffer), bytearray()
                return data
            while len(self._buffer) < size:
                part = next(self._parts, None)
                if part is None:
                    break
                self._buffer.extend(part)
        except httpx.HTTPError as exc:
            report_failure(OPENSEARCH, self._operation, exc)
            raise urllib.error.URLError(type(exc).__name__) from exc
        data, self._buffer = bytes(self._buffer[:size]), self._buffer[size:]
        return data

    def drain(self) -> None:
        """Read what the caller left unread (up to 1 MiB) so the connection goes back to the pool.

        A response closed with unread body closes its connection instead; a larger remainder is left to that.
        """
        drained = 0
        try:
            for part in self._parts:
                drained += len(part)
                if drained > _DRAIN_LIMIT:
                    return
        except httpx.HTTPError:
            return


def _operation(method: str, url: str) -> str:
    """The API name of a request (`_bulk`, `_search`), or its method; never an index, an id or a query."""
    path = url.split("?", 1)[0]
    return next((part for part in reversed(path.split("/")) if re.fullmatch(r"_[a-z_]+", part)), method.lower())


def _report_refusal(operation: str, status: int, body: bytes) -> None:
    """Log OpenSearch's error type (a fixed word such as `mapper_parsing_exception`), never its reason text."""
    try:
        code = json.loads(body)["error"]["type"]
    except (ValueError, KeyError, TypeError):
        code = None
    if code != "resource_already_exists_exception":
        report_status(OPENSEARCH, operation, status, code=code, normal=NORMAL_ANSWERS)


@contextmanager
def open_request(settings: Settings, method: str, url: str, body: bytes = b"", *,
                 content_type: str = "application/json", timeout: float | None = None) -> Iterator[Response]:
    """Send one request with the service account. Non-2xx raises HTTPError; transport failures raise URLError.

    It waits for the dependency timeout (DEPTIME642-001); only tests and tools pass their own `timeout`."""
    operation = _operation(method, url)
    timeout = settings.dependency_timeout_seconds if timeout is None else timeout
    try:
        with client(settings).stream(method, url, content=body, headers=_headers(settings, content_type), timeout=timeout) as response:
            if not 200 <= response.status_code < 300:
                payload = bytearray()
                for part in response.iter_bytes():
                    payload.extend(part)
                    if len(payload) >= _ERROR_BODY_LIMIT:
                        break
                _report_refusal(operation, response.status_code, bytes(payload))
                headers = http.client.HTTPMessage()
                for name, value in response.headers.items():
                    headers[name] = value
                raise urllib.error.HTTPError(url, response.status_code, response.reason_phrase, headers, io.BytesIO(bytes(payload)))
            wrapped = Response(response, operation)
            yield wrapped
            wrapped.drain()
    except httpx.HTTPError as exc:
        report_failure(OPENSEARCH, operation, exc)
        raise urllib.error.URLError(type(exc).__name__) from exc
    except httpx.InvalidURL as exc:
        raise urllib.error.URLError("InvalidURL") from exc


def request(settings: Settings, method: str, url: str, body: bytes = b"", *, errors: OpenSearchErrors,
            content_type: str = "application/json", allow_existing_index: bool = False, allow_missing: bool = False,
            read_json: bool = False, timeout: float | None = None) -> object:
    """One request with the adapters' rules: JSON body when asked, 404 (and 400 for an existing index) when allowed."""
    try:
        with open_request(settings, method, url, body, content_type=content_type, timeout=timeout) as response:
            if not read_json:
                return None
            try:
                return json.loads(response.read().decode("utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise AppError(*errors.failed[:2], status_code=errors.failed[2]) from exc
    except urllib.error.HTTPError as exc:
        if allow_existing_index and exc.code == 400:
            return None
        if allow_missing and exc.code == 404:
            return None
        raise AppError(*errors.failed[:2], status_code=errors.failed[2]) from exc
    except OSError as exc:
        raise AppError(*errors.unavailable[:2], status_code=errors.unavailable[2]) from exc
