from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import quote, urlparse, urlunsplit

import httpx

from app.api.schemas import DataSourceConnectionPayload
from app.core.config import Settings
from app.core.dependency_log import AI_MODEL, EXTERNAL_SOURCE, report_failure, report_status
from app.core.errors import AppError
from app.domain.model_credentials import resolve_model_credential
from app.db.models import AIModel, DataConnection
from app.domain.connection_evidence import ai_model_connection_fingerprint, data_connection_fingerprint
from app.integrations.provider_http import provider_tls, timeout_setting, verify_tls_setting
from app.integrations.remote_sources import HTTPRemoteSourceClient
from app.integrations.s3_storage import S3ClientConfig, S3ObjectStorage
from app.security.secrets import resolve_runtime_secret


@dataclass(frozen=True)
class ConnectionProbeResult:
    fingerprint: str
    latency_ms: int
    detail_code: str
    token_usage: dict | None = None
    embedding_dimension: int | None = None


def probe_ai_model(settings: Settings, model: AIModel) -> ConnectionProbeResult:
    started = time.monotonic()
    if model.model_type == "OCR":
        from app.domain.ocr_capabilities import require_native_capabilities
        require_native_capabilities(model)
    api_key = _resolve_model_credential(settings, model)
    if model.model_type == "Reranker":
        # RERANK486-001: a rerank model is proven by one real /rerank call returning a score per text.
        from app.domain.reranking import rerank_scores
        try:
            scores = rerank_scores(model, PROBE_RERANK_QUERY, list(PROBE_RERANK_TEXTS), settings)
        except AppError as exc:
            raise _invocation_error(exc) from exc
        if len(scores) != len(PROBE_RERANK_TEXTS):
            raise AppError("model_response_invalid", "Rerank model returned an invalid response", status_code=503)
        return ConnectionProbeResult(ai_model_connection_fingerprint(model), _latency_ms(started), "provider_invocation_ready")
    _probe_http_model(model, api_key, settings)
    # CHG-425 FIX425-001..004: the model exists; now prove one real request is accepted.
    usage, dimension = _probe_model_invocation(model, api_key, settings)
    return ConnectionProbeResult(ai_model_connection_fingerprint(model), _latency_ms(started), "provider_invocation_ready",
                                 token_usage=usage, embedding_dimension=dimension)


PROBE_EMBEDDING_TEXT = "NomoSmart connection test"
PROBE_RERANK_QUERY = "What does the connection test check?"
PROBE_RERANK_TEXTS = ("The connection test checks that the rerank model answers.", "Unrelated text about the weather.")


def _probe_model_invocation(model: AIModel, api_key: str | None, settings: Settings) -> tuple[dict | None, int | None]:
    try:
        # Tested with the same minimal request as Chat.
        if model.model_type in {"Chat", "Judge", "Tagging"}:  # Tagging: CHG-510 TAGM510-001
            from app.domain.ai_provider import probe_chat_invocation
            return probe_chat_invocation(model, settings), None
        if model.model_type == "Embedding":
            return _probe_embedding_invocation(model, settings)
        if model.model_type == "OCR":
            return _probe_ocr_token_count(model, api_key), None
    except AppError as exc:
        raise _invocation_error(exc) from exc
    return None, None


def _probe_embedding_invocation(model: AIModel, settings: Settings) -> tuple[dict | None, int]:
    from app.domain.embeddings import _openai_embedding_vectors, _post_openai_embeddings
    response = _post_openai_embeddings(model, settings, [PROBE_EMBEDDING_TEXT])
    if not isinstance(response, dict):
        raise AppError("embedding_response_invalid", "Embedding adapter response is invalid", status_code=502)
    vectors = _openai_embedding_vectors(response)
    if len(vectors) != 1 or not vectors[0]:
        raise AppError("embedding_response_invalid", "Embedding adapter returned no probe vector", status_code=502)
    dimension = len(vectors[0])
    configured = (model.config or {}).get("embedding_dimension")
    if type(configured) is int and configured > 0 and configured != dimension:
        raise AppError("embedding_dimension_mismatch", "Embedding dimension does not match the model setting", status_code=422,
                       details={"configured": configured, "actual": dimension})
    usage = response.get("usage") if isinstance(response.get("usage"), dict) else None
    return usage, dimension


def _probe_ocr_token_count(model: AIModel, api_key: str | None) -> dict | None:
    """Count input tokens only; no recognition or generation request is sent (FIX425-003)."""
    from app.domain.ocr_capabilities import require_native_capabilities
    from app.domain.ocr_native import _tls
    from app.domain.ocr_timeout_policy import OCRRequestWindow
    from app.integrations.ocr_transport import post_ocr_json
    if not api_key:
        raise AppError("model_credential_required", "Model provider credential is required", status_code=422)
    capabilities = require_native_capabilities(model)
    config = model.config or {}
    timeout = timeout_setting(config.get("timeout_seconds") or config.get("timeout"), default=30, maximum=120)
    started = time.monotonic()
    window = OCRRequestWindow(started, started + timeout, "connection_test")
    body = {"model": capabilities.model_name, "input": PROBE_EMBEDDING_TEXT, "truncation": "disabled"}
    count = post_ocr_json(url=capabilities.count_url, headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        body=body, verify=_tls(config), window=window, max_request_bytes=65536, max_response_bytes=65536)
    tokens = count.get("input_tokens")
    if type(tokens) is not int or tokens <= 0:
        raise AppError("ocr_native_token_count_unavailable", "Provider input-token count is unavailable", status_code=502)
    return {"input_tokens": tokens, "output_tokens": 0, "total_tokens": tokens}


REJECTION_CODES = {"model_invocation_failed", "embedding_adapter_provider_rejected", "ocr_adapter_provider_rejected"}
UNAVAILABLE_CODES = {"model_provider_unavailable", "embedding_adapter_unavailable"}


def _invocation_error(exc: AppError) -> AppError:
    """Map a probe request failure onto the connection-test codes (FIX425-004).

    Only the provider HTTP status code is carried; provider bodies, URLs and
    credentials never leave this function.
    """
    status = exc.details.get("status_code") if isinstance(exc.details, dict) else None
    if exc.code in REJECTION_CODES:
        if status in {401, 403}:
            return AppError("model_authentication_failed", "Model provider authentication failed", status_code=503)
        if isinstance(status, int) and 300 <= status < 400:
            return AppError("model_redirect_not_allowed", "Model provider redirect is not allowed", status_code=422)
        return AppError("model_invocation_rejected", "Model exists but the provider rejected the test request", status_code=503,
                        details={"status_code": status} if isinstance(status, int) else {})
    if exc.code in UNAVAILABLE_CODES:
        return AppError("model_connection_failed", "Model provider connection failed", status_code=503)
    return exc


def probe_data_source_candidate(settings: Settings, payload: DataSourceConnectionPayload) -> ConnectionProbeResult:
    started = time.monotonic()
    credential = _resolve_candidate_credential(settings, payload.credential, payload.credential_secret_ref)
    _probe_data_source_values(settings, payload, credential)
    fingerprint = _candidate_fingerprint(payload, credential_configured=bool(credential))
    return ConnectionProbeResult(fingerprint, _latency_ms(started), "remote_object_ready")


def probe_stored_data_connection(settings: Settings, connection: DataConnection) -> ConnectionProbeResult:
    from app.domain.data_sync import _http_headers, _s3_connection_storage

    started = time.monotonic()
    metadata = connection.connection_metadata or {}
    identity = connection.source_identity or {}
    file_name = str(identity.get("file_name") or connection.name)
    remote_path = str(identity.get("remote_path") or "")
    timeout = timeout_setting(metadata.get("timeout_seconds"), default=30)
    if connection.service_type == "S3":
        storage = _s3_connection_storage(settings, connection)
        storage.object_status(bucket=str(metadata.get("bucket") or ""), key=_object_key(remote_path, file_name))
    elif connection.service_type == "HTTP_API":
        HTTPRemoteSourceClient().probe(url=str(identity.get("url") or ""), headers=_http_headers(settings, connection), timeout_seconds=timeout, verify_tls=bool(metadata.get("verify_tls", True)), allowed_hosts=settings.http_source_allowed_hostnames, allowed_networks=settings.http_source_allowed_networks)
    else:
        raise AppError("unsupported_protocol", "Data source protocol is not supported", status_code=422)
    return ConnectionProbeResult(data_connection_fingerprint(connection), _latency_ms(started), "remote_object_ready")


def _probe_data_source_values(settings: Settings, payload: DataSourceConnectionPayload, credential: str | None) -> None:
    if payload.service_type == "HTTP_API":
        headers = {key: value for key, value in payload.headers.items() if key.lower() not in {"authorization", "cookie", "set-cookie"}}
        if payload.auth_mode == "bearer":
            headers["authorization"] = f"Bearer {credential or ''}"
        elif payload.auth_mode == "api_key_header" and payload.api_key_header_name:
            headers[payload.api_key_header_name] = credential or ""
        HTTPRemoteSourceClient().probe(url=payload.url or "", headers=headers, timeout_seconds=payload.timeout_seconds, verify_tls=payload.verify_tls, allowed_hosts=settings.http_source_allowed_hostnames, allowed_networks=settings.http_source_allowed_networks)
        return
    if not credential:
        raise AppError("data_source_credential_required", "Data source credential is required for live testing", status_code=422)
    if payload.service_type == "S3":
        config = _candidate_s3_config(payload, credential)
        S3ObjectStorage(config, dependency=EXTERNAL_SOURCE).object_status(bucket=payload.bucket or "", key=_object_key(payload.remote_path, payload.file_name))
        return
    raise AppError("unsupported_protocol", "Data source protocol is not supported", status_code=422)




def _probe_http_model(model: AIModel, api_key: str | None, settings: Settings) -> None:
    config = model.config or {}
    provider = model.provider.strip().lower()
    model_name = str(config.get("model_name") or model.name).strip()
    timeout = timeout_setting(config.get("timeout_seconds") or config.get("timeout"), default=30, maximum=120)
    verify_tls = verify_tls_setting(config)
    if provider == "gemini":
        if not api_key:
            raise AppError("model_credential_required", "Model provider credential is required", status_code=422)
        version = settings.provider_gemini_api_version.strip("/")
        base = _model_base_url(str(config.get("base_url") or model.endpoint or _provider_root(settings.provider_gemini_base_url, version)))
        url = f"{base}/{version}/models/{quote(model_name, safe='')}"
        headers = {"x-goog-api-key": api_key}
    elif provider == "claude":
        if not api_key:
            raise AppError("model_credential_required", "Model provider credential is required", status_code=422)
        base = _model_base_url(str(config.get("base_url") or model.endpoint or _provider_root(settings.provider_anthropic_base_url, "v1")))
        url = f"{base}/v1/models/{quote(model_name, safe='')}"
        headers = {"x-api-key": api_key, "anthropic-version": str(config.get("anthropic_version") or settings.provider_anthropic_version)}
    elif provider == "ollama":
        base = _model_base_url(str(config.get("base_url") or model.endpoint or ""))
        if not base:
            raise AppError("model_endpoint_required", "Model provider endpoint is required", status_code=422)
        url = f"{base}/api/tags"
        headers = {}
    else:
        base = _model_base_url(str(config.get("base_url") or model.endpoint or ""))
        if not base:
            raise AppError("model_endpoint_required", "Model provider endpoint is required", status_code=422)
        if not api_key and provider in {"openai", "vllm", "custom"}:
            raise AppError("model_credential_required", "Model provider credential is required", status_code=422)
        url = f"{base}/models" if not base.endswith("/models") else base
        headers = {"authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        # Honors the environment proxy settings; TLS keeps the fixed CA bundle.
        with httpx.Client(timeout=timeout, verify=provider_tls(verify_tls), follow_redirects=False, trust_env=True) as client:  # CHG-535 RUNTIME535-001
            response = client.get(url, headers=headers)
    except httpx.TimeoutException as exc:
        report_failure(AI_MODEL, "connection_test", exc)
        raise AppError("model_connection_timeout", "Model provider connection timed out", status_code=503) from exc
    except httpx.HTTPError as exc:
        report_failure(AI_MODEL, "connection_test", exc)
        raise AppError("model_connection_failed", "Model provider connection failed", status_code=503) from exc
    report_status(AI_MODEL, "connection_test", response.status_code, normal=frozenset())
    if 300 <= response.status_code < 400:
        raise AppError("model_redirect_not_allowed", "Model provider redirect is not allowed", status_code=422)
    if response.status_code in {401, 403} or (provider == "gemini" and _gemini_api_key_invalid(response)):
        raise AppError("model_authentication_failed", "Model provider authentication failed", status_code=503)
    if response.status_code >= 400:
        raise AppError("model_connection_failed", "Model provider rejected the readiness request", status_code=503, details={"status_code": response.status_code})
    try:
        payload = response.json()
    except ValueError as exc:
        raise AppError("model_response_invalid", "Model provider returned invalid JSON", status_code=503) from exc
    if not _model_exists(payload, model_name, provider):
        raise AppError("model_not_available", "Configured model was not found at the provider", status_code=503)


def _gemini_api_key_invalid(response: httpx.Response) -> bool:
    """GEMAUTH508-001: Google answers an invalid API key with HTTP 400 and reason API_KEY_INVALID.

    The body is only inspected for that reason; it is never stored, logged or returned.
    """
    if response.status_code != 400:
        return False
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return False
    details = error.get("details") if isinstance(error, dict) else None
    return isinstance(details, list) and any(isinstance(item, dict) and item.get("reason") == "API_KEY_INVALID" for item in details)


def _model_exists(payload: object, model_name: str, provider: str) -> bool:
    if not isinstance(payload, dict):
        return False
    if provider in {"gemini", "claude"}:
        value = str(payload.get("name") or payload.get("id") or "")
        return value == model_name or value.endswith(f"/{model_name}")
    rows = payload.get("models") if provider == "ollama" else payload.get("data")
    if not isinstance(rows, list):
        return False
    names = {str(row.get("name") or row.get("model") or row.get("id") or "") for row in rows if isinstance(row, dict)}
    return model_name in names


def _provider_root(base_url: str, version: str) -> str:
    """Strip a trailing API version segment from a configured provider default base URL."""
    root = base_url.rstrip("/")
    return root[: -len(version) - 1] if version and root.endswith("/" + version) else root


def _model_base_url(value: str) -> str:
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AppError("model_endpoint_invalid", "Model provider endpoint must be an HTTP(S) URL without credentials or query parameters", status_code=422)
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/embeddings", "/responses", "/models"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)]
            break
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).rstrip("/")


def _resolve_model_credential(settings: Settings, model: AIModel) -> str | None:
    return resolve_model_credential(settings, model)


def _resolve_candidate_credential(settings: Settings, credential: str | None, secret_ref: str | None) -> str | None:
    if secret_ref:
        return resolve_runtime_secret(settings, secret_ref)
    if credential and settings.app_env == "production":
        raise AppError("plaintext_runtime_credential_forbidden", "Plaintext runtime credentials are not permitted in production", status_code=422)
    return credential


def _candidate_s3_config(payload: DataSourceConnectionPayload, credential: str) -> S3ClientConfig:
    stripped = credential.strip()
    try:
        values = json.loads(stripped) if stripped.startswith("{") else {"access_key": payload.username, "secret_key": credential}
    except json.JSONDecodeError as exc:
        raise AppError("s3_connection_credential_invalid", "S3 credential JSON is invalid", status_code=422) from exc
    if not isinstance(values, dict) or not values.get("access_key") or not values.get("secret_key"):
        raise AppError("s3_connection_credential_invalid", "S3 credential is incomplete", status_code=422)
    return S3ClientConfig(endpoint_url=payload.host, region=payload.region or "", access_key=str(values["access_key"]), secret_key=str(values["secret_key"]), verify_tls=payload.verify_tls, session_token=str(values.get("session_token") or "") or None)


def _candidate_fingerprint(payload: DataSourceConnectionPayload, *, credential_configured: bool) -> str:
    import hashlib

    values = payload.model_dump(exclude={"credential"}, mode="json")
    values["credential_configured"] = credential_configured
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _object_key(remote_path: str, file_name: str) -> str:
    return str(PurePosixPath(remote_path.strip("/") or ".") / file_name).removeprefix("./")


def _latency_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))
