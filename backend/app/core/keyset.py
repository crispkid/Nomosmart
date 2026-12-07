"""Shared keyset (cursor) pagination over a (timestamp, id) order.

List endpoints page by ``(time_column, id_column)``, newest first unless ``descending=False``. The cursor is signed by
``app.core.cursor`` and carries the filter hash, so a cursor is refused when the filters change. Payload key names
stay per endpoint (``time_key``/``id_key``/``filter_key``) so cursors issued before this helper keep working.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.cursor import decode_cursor, encode_cursor
from app.core.errors import AppError


class KeysetPage(NamedTuple):
    rows: list[Any]
    next_cursor: str | None
    has_more: bool


def time_id_page(
    session: Session,
    statement,
    *,
    settings: Settings,
    namespace: str,
    cursor: str | None,
    limit: int,
    time_column,
    id_column,
    filter_hash: str,
    mismatch_message: str,
    descending: bool = True,
    time_key: str | None = None,
    id_key: str = "id",
    filter_key: str = "filter",
    mismatch_code: str = "cursor_scope_mismatch",
) -> KeysetPage:
    """Run ``statement`` (a select of one ORM entity) for one page of at most ``limit`` rows."""
    time_key = time_key or time_column.key
    if cursor:
        payload = decode_cursor(settings, namespace=namespace, value=cursor)
        if payload.get(filter_key) != filter_hash:
            raise AppError(mismatch_code, mismatch_message, status_code=422)
        try:
            cursor_time = datetime.fromisoformat(str(payload[time_key]))
            cursor_id = UUID(str(payload[id_key]))
        except (KeyError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
        if descending:
            boundary = or_(time_column < cursor_time, (time_column == cursor_time) & (id_column < cursor_id))
        else:
            boundary = or_(time_column > cursor_time, (time_column == cursor_time) & (id_column > cursor_id))
        statement = statement.where(boundary)
    ordering = (time_column.desc(), id_column.desc()) if descending else (time_column.asc(), id_column.asc())
    rows = list(session.scalars(statement.order_by(*ordering).limit(limit + 1)))
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(
            settings,
            namespace=namespace,
            payload={
                filter_key: filter_hash,
                time_key: getattr(last, time_column.key).isoformat(),
                id_key: str(getattr(last, id_column.key)),
            },
        )
    return KeysetPage(rows, next_cursor, has_more)
