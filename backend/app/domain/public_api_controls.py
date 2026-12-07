from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.encryption import EnvelopeCipher
from app.core.errors import AppError
from app.core.idempotency import canonical_request_hash, storage_scope, validate_replay
from app.db.models import ChatFeedbackEvent, IdempotencyKey
from app.integrations.redis_ha import shared_redis_client


_RATE_LIMIT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""


@dataclass(frozen=True)
class IdempotencyReplay:
    status_code: int
    body: dict[str, Any]


def keyed_fingerprint(settings: Settings, namespace: str, value: str) -> str:
    return hmac.new(settings.encryption_key_bytes, f"{namespace}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()


def end_user_identity_hash(settings: Settings, employee_id: str) -> str:
    return keyed_fingerprint(settings, "public-end-user", employee_id.strip())


def require_idempotency_key(value: str | None) -> str:
    key = (value or "").strip()
    if len(key) < 8 or len(key) > 255 or any(ord(character) < 33 or ord(character) > 126 for character in key):
        raise AppError("idempotency_key_required", "A valid Idempotency-Key header is required", status_code=422)
    return key


def begin_idempotent_operation(
    session: Session,
    settings: Settings,
    *,
    scope: str,
    raw_key: str | None,
    request_payload: object,
) -> tuple[IdempotencyReplay | None, IdempotencyKey]:
    key = require_idempotency_key(raw_key)
    scope = storage_scope(scope)
    key_hash = keyed_fingerprint(settings, "public-idempotency", key)
    request_hash = canonical_request_hash(request_payload)
    now = datetime.now(UTC)
    existing = session.scalar(select(IdempotencyKey).where(IdempotencyKey.scope == scope, IdempotencyKey.key == key_hash))
    if existing is not None and existing.expires_at <= now:
        session.delete(existing)
        session.flush()
        existing = None
    if existing is not None:
        return _existing_idempotency(existing, request_hash, now, settings), existing
    record = IdempotencyKey(
        scope=scope,
        key=key_hash,
        request_hash=request_hash,
        status="in_progress",
        expires_at=now + timedelta(hours=settings.public_api_idempotency_ttl_hours),
        created_at=now,
    )
    try:
        with session.begin_nested():
            session.add(record)
            session.flush()
    except IntegrityError:
        existing = session.scalar(select(IdempotencyKey).where(IdempotencyKey.scope == scope, IdempotencyKey.key == key_hash))
        if existing is None:
            raise
        return _existing_idempotency(existing, request_hash, now, settings), existing
    return None, record


def _existing_idempotency(record: IdempotencyKey, request_hash: str, now: datetime, settings: Settings) -> IdempotencyReplay | None:
    validate_replay(record.request_hash, request_hash)
    if record.status in {"completed", "failed"} and record.response_summary is not None:
        return IdempotencyReplay(status_code=record.response_status or 200, body=_opened_replay(settings, record))
    lease_deadline = record.created_at + timedelta(seconds=settings.public_api_idempotency_lease_seconds)
    if lease_deadline <= now:
        record.status = "expired"
        record.expires_at = now
        raise AppError("idempotency_key_expired", "The previous idempotent operation lease expired; use a new key", status_code=409)
    raise AppError("idempotency_key_in_progress", "Idempotency key is already processing", status_code=409)


# CHG-536 IDEMSEAL536-001..003: the replayed response is stored encrypted with the APP key, bound to its scope and key
# hash. Rows written before this change hold the response as plain JSON; they are still read until they expire (Q8 A).
_SEALED = "nomosmart_sealed"


def _replay_context(record: IdempotencyKey) -> str:
    return f"idempotency:{record.scope}:{record.key}"


def _sealed_replay(record: IdempotencyKey, body: dict[str, Any], settings: Settings | None) -> dict[str, Any]:
    cipher = EnvelopeCipher((settings or get_settings()).encryption_key_bytes)
    return {_SEALED: 1, "ciphertext": cipher.encrypt(json.dumps(body, separators=(",", ":")), context=_replay_context(record))}


def _opened_replay(settings: Settings, record: IdempotencyKey) -> dict[str, Any]:
    stored = record.response_summary
    if isinstance(stored, dict) and set(stored) == {_SEALED, "ciphertext"}:
        return json.loads(EnvelopeCipher(settings.encryption_key_bytes).decrypt(stored["ciphertext"], context=_replay_context(record)))
    return stored  # written before CHG-536; expires with its record


def complete_idempotent_operation(record: IdempotencyKey, body: dict[str, Any], *, status_code: int = 200,
                                  settings: Settings | None = None) -> None:
    record.status = "completed"
    record.response_status = status_code
    record.response_summary = _sealed_replay(record, body, settings)
    record.completed_at = datetime.now(UTC)


def fail_idempotent_operation(record: IdempotencyKey, error: AppError, *, settings: Settings | None = None) -> None:
    record.status = "failed"
    record.response_status = error.status_code
    record.response_summary = _sealed_replay(record, {"error": {"code": error.code, "message": error.message}}, settings)
    record.completed_at = datetime.now(UTC)


def release_idempotent_operation(session: Session, record: IdempotencyKey) -> None:
    """CHG-440 PUBIDEM440-001/003: forget a key whose request failed before any model call.

    Only the technical lease row is removed (as with lease expiry); request logs, failure counts
    and usage records stay. A retry with the same key and payload is then processed anew.
    """
    session.delete(record)


def enforce_rate_limit(settings: Settings, *, dimension: str, limit: int) -> None:
    key = f"nomosmart:public-api:rate:{keyed_fingerprint(settings, 'rate', dimension)}"
    try:
        client = shared_redis_client(
            settings,
            decode_responses=True,
        )
        count = int(client.eval(_RATE_LIMIT_SCRIPT, 1, key, settings.public_api_rate_limit_window_seconds))
    except redis.RedisError as exc:
        raise AppError("public_api_rate_limit_unavailable", "Public API rate limiting is unavailable", status_code=503) from exc
    if count > limit:
        raise AppError("public_api_rate_limited", "API rate limit exceeded", status_code=429)


def encrypt_payload(settings: Settings, response_id: object, field: str, value: object) -> str:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return EnvelopeCipher(settings.encryption_key_bytes).encrypt(serialized, context=f"public-response:{response_id}:{field}")


def decrypt_feedback_metadata(session: Session, key: bytes, event: ChatFeedbackEvent) -> str:
    """Read durable event AAD, or the exact recoverable legacy operation AAD.

    This is for bounded maintenance; it never exposes caller metadata via HTTP.
    Missing legacy context is an explicit refusal, never a guessed UUID.
    """
    if not event.public_response_id or not event.end_user_metadata_encrypted:
        raise AppError("feedback_encryption_context_unavailable", "Feedback encryption context is unavailable", status_code=422)
    cipher = EnvelopeCipher(key)
    prefix = f"public-response:{event.public_response_id}:feedback:"
    try:
        return cipher.decrypt(event.end_user_metadata_encrypted, context=f"{prefix}{event.id}:end-user")
    except AppError as exc:
        if exc.code != "invalid_encrypted_value":
            raise
    if not event.integration_client_id or not event.idempotency_key_hash:
        raise AppError("feedback_encryption_context_unavailable", "Feedback encryption context is unavailable", status_code=422)
    operation_id = session.scalar(select(IdempotencyKey.id).where(
        IdempotencyKey.scope == storage_scope(f"public-feedback:{event.integration_client_id}:{event.public_response_id}"),
        IdempotencyKey.key == event.idempotency_key_hash,
    ))
    if operation_id is None:
        raise AppError("feedback_encryption_context_unavailable", "Feedback encryption context is unavailable", status_code=422)
    return cipher.decrypt(event.end_user_metadata_encrypted, context=f"{prefix}{operation_id}:end-user")
