from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, urljoin, urlparse
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import httpx

from app.core.config import Settings
from app.core.dependency_log import S3, report_failure, report_status
from app.core.errors import AppError
from app.domain.document_imports import ObjectStorage, StoredObject
from app.domain.upload_content import UploadContent, as_content


class RemoteObject:
    def __init__(self, *, body: bytes, etag: str | None = None, content_type: str | None = None, content_length: int | None = None) -> None:
        self.body = body
        self.etag = etag
        self.content_type = content_type
        self.content_length = content_length


@dataclass(frozen=True)
class S3ClientConfig:
    endpoint_url: str
    region: str
    access_key: str
    secret_key: str
    verify_tls: bool | ssl.SSLContext
    session_token: str | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> "S3ClientConfig":
        return cls(
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key=settings.s3_access_key_id.get_secret_value(),
            secret_key=settings.s3_secret_access_key.get_secret_value(),
            verify_tls=_settings_tls(settings)[1],
        )


# S3CLIENT538-001: one TLS setting and one connection pool per process and S3 TLS settings, reused by every
# S3ObjectStorage built from the application settings. Keyed by process id so a forked worker never reuses its
# parent's sockets. Credentials are not part of the pool: every request is signed on its own.
_SHARED_LOCK = threading.Lock()
_SHARED_TLS: dict[tuple, bool | ssl.SSLContext] = {}
_SHARED_CLIENTS: dict[tuple, httpx.Client] = {}
DELETE_BATCH_LIMIT = 1000  # S3 DeleteObjects accepts at most 1000 keys per request.
_DELETE_RESPONSE_LIMIT = 8 * 1024 * 1024
# CHG-547 XML547-001: markup declarations S3 never sends; refused before the standard-library parser sees them.
_XML_DECLARATION = re.compile(rb"<!(?:DOCTYPE|ENTITY)")


def _settings_tls(settings: Settings) -> tuple[tuple, bool | ssl.SSLContext]:
    key = (os.getpid(), bool(settings.s3_verify_tls), settings.s3_ca_cert_path.strip())
    with _SHARED_LOCK:
        verify = _SHARED_TLS.get(key)
        if verify is None:
            verify = settings.s3_httpx_verify
            _SHARED_TLS[key] = verify
        return key, verify


def _shared_client(key: tuple, verify: bool | ssl.SSLContext) -> httpx.Client:
    with _SHARED_LOCK:
        client = _SHARED_CLIENTS.get(key)
        if client is None:
            client = httpx.Client(verify=verify)
            _SHARED_CLIENTS[key] = client
        return client


# An explicit configuration is a customer's own storage (data sources) or a deployment tool; it does not follow the
# dependency timeout (DEPTIME642-001).
EXPLICIT_TIMEOUT_SECONDS = 30


class S3ObjectStorage(ObjectStorage):
    """`dependency` is the name the failure log uses (DEPLOG642-001): the system's storage, or an external source."""

    def __init__(self, settings: Settings | S3ClientConfig, *, dependency: str = S3) -> None:
        self._dependency = dependency
        if isinstance(settings, S3ClientConfig):
            # An explicit configuration (data sources, probes) keeps one-shot connections: it is not a shared setting.
            self.config, self.object_prefix, self._http = settings, "", httpx
            self._timeout: float = EXPLICIT_TIMEOUT_SECONDS
        else:
            tls_key, verify = _settings_tls(settings)
            self.config = S3ClientConfig.from_settings(settings)
            self.object_prefix = settings.s3_object_prefix
            self._http = _shared_client(tls_key, verify)
            self._timeout = settings.dependency_timeout_seconds

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        with self._stream(method, url, **kwargs) as response:
            response.read()
            return response

    @contextmanager
    def _stream(self, method: str, url: str, *, timeout: float | None = None, **kwargs) -> Iterator[httpx.Response]:
        """One request; a failure is logged once. A caller with its own `timeout` is a readiness probe with its own log."""
        verify = {"verify": self.config.verify_tls} if self._http is httpx else {}
        try:
            with self._http.stream(method, url, timeout=self._timeout if timeout is None else timeout, **verify, **kwargs) as response:
                if timeout is None:
                    report_status(self._dependency, method.lower(), response.status_code)
                yield response
        except httpx.HTTPError as exc:
            if timeout is None:
                report_failure(self._dependency, method.lower(), exc)
            raise

    def put_object(self, *, bucket: str, key: str, body: bytes | UploadContent, content_type: str | None) -> StoredObject:
        if self.object_prefix and not key.startswith(self.object_prefix):
            key = self.object_prefix + key.lstrip("/")
        if not self.config.access_key or not self.config.secret_key:
            raise AppError("s3_credentials_missing", "S3 credentials are not configured", status_code=503)
        endpoint = self.config.endpoint_url.rstrip("/") + "/"
        encoded_key = "/".join(quote(part, safe="") for part in key.split("/"))
        url = urljoin(endpoint, f"{quote(bucket, safe='')}/{encoded_key}")
        now = datetime.now(UTC)
        source = as_content(body)
        source.check_deadline()
        headers = self._signed_headers("PUT", url, b"", now, content_type, payload_hash=source.sha256, content_length=source.size)
        try:
            # Only response headers are needed. Never buffer an untrusted S3 error body.
            with self._stream("PUT", url, content=source.chunks(), headers=headers) as response:
                status, etag = response.status_code, response.headers.get("etag")
        except httpx.HTTPError as exc:
            raise AppError("s3_upload_failed", "S3 upload failed", status_code=503) from exc
        if status >= 400:
            raise AppError("s3_upload_failed", "S3 upload failed", status_code=503, details={"status_code": status})
        return StoredObject(bucket=bucket, key=key, etag=etag)

    def get_object(self, *, bucket: str, key: str, max_bytes: int | None = None) -> RemoteObject:
        if not self.config.access_key or not self.config.secret_key:
            raise AppError("s3_credentials_missing", "S3 credentials are not configured", status_code=503)
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 1):
            raise AppError("s3_read_limit_invalid", "Remote object read limit must be positive", status_code=422)
        url = self._object_url(bucket, key)
        headers = self._signed_headers("GET", url, b"", datetime.now(UTC), None)
        def check_status(status):
            if status == 404:
                raise AppError("remote_file_not_found", "Remote file was not found", status_code=404)
            if status in {401, 403}:
                raise AppError("authentication_failed", "Remote authentication failed", status_code=503)
            if status >= 400:
                raise AppError("connection_failed", "Remote object fetch failed", status_code=503, details={"status_code": status})
        try:
            if max_bytes is None:
                # Preserve existing unlimited callers; native OCR always supplies
                # its validated effective cap and uses the streaming branch.
                response = self._send("GET", url, headers=headers)
                check_status(response.status_code)
                body, metadata = response.content, response.headers
            else:
                with self._stream("GET", url, headers=headers) as response:
                    check_status(response.status_code)
                    metadata = response.headers
                    length = metadata.get("content-length")
                    if length and length.isdigit() and int(length) > max_bytes:
                        raise AppError("sync_file_too_large", "Remote file exceeds the configured size limit", status_code=413)
                    bounded = bytearray()
                    for part in response.iter_bytes(chunk_size=min(65536, max_bytes + 1)):
                        if len(part) > max_bytes - len(bounded):
                            raise AppError("sync_file_too_large", "Remote file exceeds the configured size limit", status_code=413)
                        bounded.extend(part)
                    body = bytes(bounded)
        except httpx.HTTPError as exc:
            raise AppError("connection_failed", "Remote object fetch failed", status_code=503) from exc
        length = metadata.get("content-length")
        return RemoteObject(body=body, etag=metadata.get("etag"), content_type=metadata.get("content-type"),
                            content_length=int(length) if length and length.isdigit() else len(body))

    def delete_object(self, *, bucket: str, key: str) -> None:
        url = self._object_url(bucket, key)
        headers = self._signed_headers("DELETE", url, b"", datetime.now(UTC), None)
        try:
            response = self._send("DELETE", url, headers=headers)
        except httpx.HTTPError as exc:
            raise AppError("s3_delete_failed", "S3 object deletion failed", status_code=503) from exc
        if response.status_code not in {200, 202, 204, 404}:
            raise AppError("s3_delete_failed", "S3 object deletion failed", status_code=503, details={"status_code": response.status_code})

    def delete_objects(self, *, bucket: str, keys: list[str]) -> int:
        """Delete keys with S3 DeleteObjects, at most DELETE_BATCH_LIMIT keys per request.

        A missing key counts as deleted (as in delete_object). Any other per-key error, or a refused request, raises
        s3_delete_failed after the batch; keys of earlier batches stay deleted. Returns the number of requests sent.
        """
        url = urljoin(self.config.endpoint_url.rstrip("/") + "/", f"{quote(bucket, safe='')}/") + "?delete="
        requests = 0
        for start in range(0, len(keys), DELETE_BATCH_LIMIT):
            batch = keys[start:start + DELETE_BATCH_LIMIT]
            body = ("<Delete><Quiet>true</Quiet>" + "".join(f"<Object><Key>{escape(key)}</Key></Object>" for key in batch)
                    + "</Delete>").encode("utf-8")
            headers = self._signed_headers("POST", url, body, datetime.now(UTC), "application/xml", content_length=len(body))
            headers["content-md5"] = base64.b64encode(hashlib.md5(body, usedforsecurity=False).digest()).decode("ascii")
            requests += 1
            try:
                with self._stream("POST", url, content=body, headers=headers) as response:
                    status = response.status_code
                    payload = bytearray()
                    for part in response.iter_bytes():
                        payload.extend(part)
                        if len(payload) > _DELETE_RESPONSE_LIMIT:
                            raise AppError("s3_delete_failed", "S3 object deletion failed", status_code=503)
            except httpx.HTTPError as exc:
                raise AppError("s3_delete_failed", "S3 object deletion failed", status_code=503) from exc
            if status >= 300:
                raise AppError("s3_delete_failed", "S3 object deletion failed", status_code=503, details={"status_code": status})
            failed = _delete_errors(bytes(payload))
            if failed:
                raise AppError("s3_delete_failed", "S3 object deletion failed", status_code=503, details={"failed_count": failed})
        return requests

    def object_status(self, *, bucket: str, key: str) -> tuple[str | None, int | None]:
        url = self._object_url(bucket, key)
        headers = self._signed_headers("HEAD", url, b"", datetime.now(UTC), None)
        try:
            response = self._send("HEAD", url, headers=headers)
        except httpx.HTTPError as exc:
            raise AppError("s3_object_check_failed", "S3 object readiness check failed", status_code=503) from exc
        if response.status_code == 404:
            raise AppError("s3_object_missing", "S3 object was not found after write", status_code=503)
        if response.status_code >= 400:
            raise AppError("s3_object_check_failed", "S3 object readiness check failed", status_code=503, details={"status_code": response.status_code})
        length = response.headers.get("content-length")
        return response.headers.get("etag"), int(length) if length and length.isdigit() else None

    def bucket_status(self, bucket: str, *, timeout: float | None = None) -> str:
        url = urljoin(self.config.endpoint_url.rstrip("/") + "/", f"{quote(bucket, safe='')}/")
        now = datetime.now(UTC)
        headers = self._signed_headers("HEAD", url, b"", now, None)
        try:
            response = self._send("HEAD", url, headers=headers, timeout=timeout)
        except httpx.HTTPError as exc:
            raise AppError("s3_bucket_check_failed", "S3 bucket readiness check failed", status_code=503) from exc
        if response.status_code in {200, 204}:
            return "existing"
        if response.status_code == 404:
            return "missing"
        if response.status_code != 404:
            raise AppError("s3_bucket_check_failed", "S3 bucket readiness check failed", status_code=503, details={"status_code": response.status_code})
        return "missing"

    def ensure_bucket(self, bucket: str) -> str:
        status = self.bucket_status(bucket)
        if status == "existing":
            return status
        url = urljoin(self.config.endpoint_url.rstrip("/") + "/", f"{quote(bucket, safe='')}/")
        headers = self._signed_headers("PUT", url, b"", datetime.now(UTC), None)
        try:
            response = self._send("PUT", url, headers=headers, content=b"")
        except httpx.HTTPError as exc:
            raise AppError("s3_bucket_create_failed", "S3 bucket creation failed", status_code=503) from exc
        if response.status_code not in {200, 201, 204, 409}:
            raise AppError("s3_bucket_create_failed", "S3 bucket creation failed", status_code=503, details={"status_code": response.status_code})
        return "created" if response.status_code != 409 else "existing"

    def _object_url(self, bucket: str, key: str) -> str:
        endpoint = self.config.endpoint_url.rstrip("/") + "/"
        encoded_key = "/".join(quote(part, safe="") for part in key.split("/"))
        return urljoin(endpoint, f"{quote(bucket, safe='')}/{encoded_key}")

    def _signed_headers(self, method: str, url: str, body: bytes, now: datetime, content_type: str | None, *, payload_hash: str | None = None, content_length: int | None = None) -> dict[str, str]:
        parsed = urlparse(url)
        # Only DeleteObjects sends a query ("delete="), already in canonical form; every other request has none.
        canonical_query = parsed.query
        payload_hash = payload_hash or hashlib.sha256(body).hexdigest()
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        host = parsed.netloc
        # CHG-520 S3520-001: the URL path is already percent-encoded once per segment (`_object_url`), which is the
        # SigV4 canonical form for S3; encoding it again signs "%2520" for a space and the server answers 403.
        canonical_uri = parsed.path or "/"
        headers = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type:
            headers["content-type"] = content_type
        if content_length is not None:
            headers["content-length"] = str(content_length)
        if self.config.session_token:
            headers["x-amz-security-token"] = self.config.session_token
        signed_header_names = ";".join(sorted(headers))
        canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
        canonical_request = "\n".join([method, canonical_uri, canonical_query, canonical_headers, signed_header_names, payload_hash])
        credential_scope = f"{date_stamp}/{self.config.region}/s3/aws4_request"
        string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, credential_scope, hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()])
        signature = hmac.new(_signing_key(self.config.secret_key, date_stamp, self.config.region), string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={self.config.access_key}/{credential_scope}, SignedHeaders={signed_header_names}, Signature={signature}"
        return headers


def _delete_errors(payload: bytes) -> int:
    """Count per-key errors in a DeleteObjects result; NoSuchKey counts as deleted.

    CHG-547 XML547-001: the result comes from the configured S3 endpoint and is parsed with the standard library (no
    extra dependency). A document type or entity declaration, an encoding with NUL bytes (UTF-16/32, which could hide a
    declaration from the byte check) or a result over the read limit is never parsed and counts as a failed batch, so
    no entity is ever expanded.
    """
    if not payload.strip():
        return 0
    if len(payload) > _DELETE_RESPONSE_LIMIT or b"\x00" in payload or _XML_DECLARATION.search(payload):
        return 1
    try:
        root = ElementTree.fromstring(payload)  # declarations refused above (CHG-547 XML547-001)
    except ElementTree.ParseError:
        return 1
    failed = 0
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "Error":
            continue
        code = next((child.text for child in element if child.tag.rsplit("}", 1)[-1] == "Code"), None)
        if code != "NoSuchKey":
            failed += 1
    return failed


def _signing_key(secret_key: str, date_stamp: str, region: str) -> bytes:
    date_key = hmac.new(f"AWS4{secret_key}".encode("utf-8"), date_stamp.encode("utf-8"), hashlib.sha256).digest()
    region_key = hmac.new(date_key, region.encode("utf-8"), hashlib.sha256).digest()
    service_key = hmac.new(region_key, b"s3", hashlib.sha256).digest()
    return hmac.new(service_key, b"aws4_request", hashlib.sha256).digest()
