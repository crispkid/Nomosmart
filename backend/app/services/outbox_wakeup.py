"""Start background work right after the request that queued it commits (CHG-575 PERF575-006).

Uploads, publications, validation runs and other API actions write an outbox event and used to
wait for the next Beat tick of `dispatch_outbox` (up to the configured outbox interval) before a
worker picked them up. When a transaction that added an outbox event commits, the API now sends
one `dispatch_outbox` task at once. The Beat tick stays as the safety net: a lost or refused
wake-up only means the event waits for the next tick, exactly as before.

The wake-up is sent from one daemon thread per process, with broker retries off and a short
expiry, so a slow or unavailable broker never delays or fails the request, a burst of commits
sends one task rather than one each, and a stale wake-up is dropped by the worker.
`dispatch_outbox` claims events with SKIP LOCKED, so a wake-up that overlaps a Beat tick
dispatches nothing twice.
"""
from __future__ import annotations

import logging
import os
import threading

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.db.models import OutboxEvent

logger = logging.getLogger("nomosmart.outbox")
_PENDING = "outbox_wakeup_pending"
WAKEUP_EXPIRES_SECONDS = 30
_installed = False
_lock = threading.Lock()


def _after_flush(session: Session, _context) -> None:
    if any(isinstance(item, OutboxEvent) for item in session.new):
        session.info[_PENDING] = True


def _after_commit(session: Session) -> None:
    if session.info.pop(_PENDING, False):
        wake()


def _after_soft_rollback(session: Session, previous_transaction) -> None:
    # A rolled-back savepoint leaves the flag: at worst one extra, harmless wake-up.
    if not previous_transaction.nested:
        session.info.pop(_PENDING, None)


def _send() -> None:
    try:
        from app.worker import dispatch_outbox, report_broker_failure
    except Exception as exc:
        logger.info("outbox_wakeup_not_sent", extra={"error_type": type(exc).__name__})
        return
    try:
        dispatch_outbox.apply_async(retry=False, expires=WAKEUP_EXPIRES_SECONDS)
    except Exception as exc:  # the Beat tick still dispatches the event
        report_broker_failure(exc)
        logger.info("outbox_wakeup_not_sent", extra={"error_type": type(exc).__name__})


_requested = threading.Event()
_sender: tuple[int, threading.Thread] | None = None


def _run() -> None:
    while True:
        _requested.wait()
        _requested.clear()
        _send()


def wake() -> None:
    """Ask for one dispatch; requests that arrive while one is being sent are folded into the next."""
    global _sender
    _requested.set()
    with _lock:
        if _sender is None or _sender[0] != os.getpid() or not _sender[1].is_alive():
            thread = threading.Thread(target=_run, name="outbox-wakeup", daemon=True)
            thread.start()
            _sender = (os.getpid(), thread)


def install() -> None:
    """Register the session hooks once per process (API only; the worker dispatches on its own)."""
    global _installed
    with _lock:
        if _installed:
            return
        event.listen(Session, "after_flush", _after_flush)
        event.listen(Session, "after_commit", _after_commit)
        event.listen(Session, "after_soft_rollback", _after_soft_rollback)
        _installed = True
