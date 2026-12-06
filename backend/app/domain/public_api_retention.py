from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.db.models import ChatFeedbackEvent, IdempotencyKey, PublicApiRequestLog


def enforce_public_api_retention(session: Session, *, now: datetime | None = None, batch_size: int = 500) -> dict[str, int]:
    """PUBLIC-API-003 retention: redact expired content, tombstone expired records and drop expired replay records.

    CHG-520 PAPI520-001/002: every due row is handled in one run (one commit per batch). A row that is already
    redacted and not yet due for its tombstone is never selected again, so it cannot hold back later rows.
    """
    effective_now = now or datetime.now(UTC)
    redacted = 0
    tombstoned = 0
    while True:
        rows = list(
            session.scalars(
                select(PublicApiRequestLog)
                .where(
                    PublicApiRequestLog.legal_hold.is_(False),
                    PublicApiRequestLog.deleted_at.is_(None),
                    or_(
                        (PublicApiRequestLog.redacted_at.is_(None)) & (PublicApiRequestLog.content_expires_at <= effective_now),
                        PublicApiRequestLog.retention_expires_at <= effective_now,
                    ),
                )
                .order_by(PublicApiRequestLog.content_expires_at, PublicApiRequestLog.id)
                .with_for_update(skip_locked=True)
                .limit(batch_size)
            )
        )
        for row in rows:
            if row.redacted_at is None:
                row.question = None
                row.answer = None
                row.citations = []
                row.question_encrypted = None
                row.answer_encrypted = None
                row.citations_encrypted = None
                row.end_user_metadata_encrypted = None
                row.rewritten_query_encrypted = None
                row.redacted_at = effective_now
                redacted += 1
            if row.retention_expires_at is not None and row.retention_expires_at <= effective_now:
                _tombstone(session, row, effective_now)
                tombstoned += 1
        session.commit()
        if len(rows) < batch_size:
            break
    _delete_expired_replays(session, effective_now, batch_size)
    return {"redacted": redacted, "tombstoned": tombstoned}


def _tombstone(session: Session, row: PublicApiRequestLog, now: datetime) -> None:
    row.end_user_employee_id = ""
    row.end_user_employee_name = None
    row.end_user_department = None
    row.end_user_identity_hash = None
    row.request_hash = None
    row.idempotency_key_hash = None
    row.error_message = None
    row.metadata_ = {"retention_tombstone": True}
    row.deleted_at = now
    for event in session.scalars(select(ChatFeedbackEvent).where(ChatFeedbackEvent.public_response_id == row.id)):
        event.comment = None
        event.end_user_employee_id = None
        event.end_user_employee_name = None
        event.end_user_department = None
        event.end_user_identity_hash = None
        event.end_user_metadata_encrypted = None
        event.idempotency_key_hash = None


def _delete_expired_replays(session: Session, now: datetime, batch_size: int) -> int:
    """CHG-520 PAPI520-002: an expired idempotency record is never replayed again (CHG-440), so it is removed with
    its stored response; the same rule `begin_idempotent_operation` applies when the key is reused."""
    deleted = 0
    while True:
        ids = list(session.scalars(select(IdempotencyKey.id).where(IdempotencyKey.expires_at <= now)
                                   .order_by(IdempotencyKey.expires_at).with_for_update(skip_locked=True).limit(batch_size)))
        if ids:
            session.execute(delete(IdempotencyKey).where(IdempotencyKey.id.in_(ids)))
        session.commit()
        deleted += len(ids)
        if len(ids) < batch_size:
            return deleted
