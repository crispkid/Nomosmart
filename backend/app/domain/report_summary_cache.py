"""Short-lived cache of the report summary figures (CHG-577 RPTCACHE577-001).

The home page and the reports page call `/reports/summary`, which computes about fifteen
aggregates, the project ranking and the topic table; the citation counts sum over every chat
record in scope. The result for one decided scope, date range, topic, page and filter set is
kept for `SUMMARY_CACHE_SECONDS`.

The cache never crosses an authorization boundary: each request decides its own scope first,
and the key starts with the resulting set of project IDs, not the person.

A write in this process to any table the summary reads clears the cache when the write commits,
so an action and the next summary read in the same API process agree at once. Writes from other
processes (the worker, other API processes) show up when the entry expires, at most
`SUMMARY_CACHE_SECONDS` later. The writes are seen at the engine level, so ORM sessions and plain
connections both count.
"""
from __future__ import annotations

import re
import threading
from collections.abc import Callable, Hashable
from datetime import datetime
from time import monotonic
from typing import TypeVar
from uuid import UUID

from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.db.models import (
    AIModel,
    AIModelUsageEvent,
    ApprovalRequest,
    ChatFeedbackEvent,
    ChatRecord,
    Document,
    DocumentReference,
    DocumentReferenceEvent,
    DocumentVersion,
    DocumentVersionStation,
    OCRDocumentReceipt,
    PipelineRun,
    PipelineRunStep,
    Project,
    ValidationRun,
    ValidationRunItem,
)

SUMMARY_CACHE_SECONDS = 30.0
SUMMARY_CACHE_MAX_ENTRIES = 256
# Every table the report routes read; a committed write to one of them clears the cache.
REPORT_TABLES = frozenset(
    model.__table__.name
    for model in (
        AIModel, AIModelUsageEvent, ApprovalRequest, ChatFeedbackEvent, ChatRecord, Document,
        DocumentReference, DocumentReferenceEvent, DocumentVersion, DocumentVersionStation,
        OCRDocumentReceipt, PipelineRun, PipelineRunStep, Project, ValidationRun, ValidationRunItem,
    )
)
_WRITE = re.compile(r'^\s*(?:insert\s+into|update|delete\s+from)\s+(?:\w+\.)?"?(\w+)"?', re.IGNORECASE)
_PENDING = "report_summary_cache_write"

T = TypeVar("T")
_entries: dict[Hashable, tuple[float, int, object]] = {}
_generation = 0
_lock = threading.Lock()
_installed = False


def summary_key(project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None) -> Hashable:
    return (None if project_ids is None else frozenset(project_ids), date_from, date_to)


def cached(key: Hashable, compute: Callable[[], T]) -> T:
    """Return the figures for `key`, computing them when absent, expired or written since."""
    now = monotonic()
    with _lock:
        hit = _entries.get(key)
        generation = _generation
        if hit is not None and now - hit[0] < SUMMARY_CACHE_SECONDS and hit[1] == generation:
            return hit[2]  # type: ignore[return-value]
    value = compute()
    with _lock:
        if generation == _generation:  # a write committed while computing: do not keep older figures
            if len(_entries) >= SUMMARY_CACHE_MAX_ENTRIES:
                for stale in [k for k, (at, gen, _) in _entries.items() if now - at >= SUMMARY_CACHE_SECONDS or gen != _generation]:
                    del _entries[stale]
                if len(_entries) >= SUMMARY_CACHE_MAX_ENTRIES:
                    del _entries[min(_entries, key=lambda k: _entries[k][0])]
            _entries[key] = (now, generation, value)
    return value


def invalidate() -> None:
    global _generation
    with _lock:
        _generation += 1
        _entries.clear()


def _after_cursor_execute(conn, _cursor, statement, _parameters, _context, _executemany) -> None:
    match = _WRITE.match(statement)
    if match and match.group(1).lower() in REPORT_TABLES:
        conn.info[_PENDING] = True


def _commit(conn) -> None:
    if conn.info.pop(_PENDING, False):
        invalidate()


def _rollback(conn) -> None:
    conn.info.pop(_PENDING, None)


def install() -> None:
    """Listen for committed writes on every engine of this process; safe to call more than once."""
    global _installed
    with _lock:
        if _installed:
            return
        event.listen(Engine, "after_cursor_execute", _after_cursor_execute)
        event.listen(Engine, "commit", _commit)
        event.listen(Engine, "rollback", _rollback)
        _installed = True
