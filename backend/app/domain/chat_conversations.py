"""Conversation identity is global; reading a Project is not owning its chats.

Read projections use metadata only. Mutations serialize on one conversation lock before any
provider work (CHG-606 CONVLOCK606-001: a Redis lock, so a question no longer keeps a database
transaction open while it waits for a model). A question holds the lock for its whole turn with
`hold_conversation`; a short write takes it with `lock_conversation` until its transaction ends.
"""
import logging
import secrets
import threading
import time
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

import redis
from sqlalchemy import event, select
from sqlalchemy.orm import Session, SessionTransaction

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import ChatRecord
from app.integrations.redis_ha import shared_redis_client

logger = logging.getLogger(__name__)

# D606-05: a lock lives 60 seconds and its holder renews it every 20 seconds, so a holder that dies
# blocks its conversation for at most a minute while a slow model call keeps it.
LOCK_TTL_MS = 60_000
RENEW_SECONDS = 20
LOCK_PREFIX = "nomosmart:chat:conversation-lock:"
_RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
_HELD: ContextVar[frozenset[UUID]] = ContextVar("nomosmart_held_conversations", default=frozenset())
_SESSION_LOCKS = "nomosmart.conversation_locks"


class ConversationLock:
    """One conversation's lock, owned by a random token; only the owner renews or releases it."""

    def __init__(self, conversation_id: UUID):
        self.key = LOCK_PREFIX + str(conversation_id)
        self.token = secrets.token_hex(16)
        self._released = False

    @staticmethod
    def _client():
        return shared_redis_client(get_settings(), decode_responses=True)

    def acquire(self) -> None:
        try:
            acquired = self._client().set(self.key, self.token, nx=True, px=LOCK_TTL_MS)
        except redis.RedisError as exc:
            raise AppError("conversation_lock_unavailable", "Conversation locking is unavailable; retry later", status_code=503) from exc
        if not acquired:
            # Do not wait on an in-flight model request; a retryable conflict cannot call a provider or write a turn.
            raise AppError("conversation_busy", "Conversation is processing another request; retry later", status_code=409)
        _RENEWER.add(self)

    def renew(self) -> bool:
        return bool(self._client().eval(_RENEW, 1, self.key, self.token, LOCK_TTL_MS))

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        _RENEWER.discard(self)
        try:
            self._client().eval(_RELEASE, 1, self.key, self.token)
        except redis.RedisError:
            logger.warning("conversation lock release failed; it expires within %s ms", LOCK_TTL_MS)


class _Renewer:
    """One background thread renews every held lock (not one thread per question)."""

    def __init__(self) -> None:
        self._locks: set[ConversationLock] = set()
        self._mutex = threading.Lock()
        self._thread: threading.Thread | None = None

    def add(self, lock: ConversationLock) -> None:
        with self._mutex:
            self._locks.add(lock)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="conversation-lock-renewer", daemon=True)
                self._thread.start()

    def discard(self, lock: ConversationLock) -> None:
        with self._mutex:
            self._locks.discard(lock)

    def _run(self) -> None:
        while True:
            time.sleep(RENEW_SECONDS)
            with self._mutex:
                locks = list(self._locks)
            for lock in locks:
                try:
                    if not lock.renew():
                        logger.warning("conversation lock expired before its holder finished")
                        self.discard(lock)
                except redis.RedisError:
                    logger.warning("conversation lock renewal failed; retrying in %s seconds", RENEW_SECONDS)


_RENEWER = _Renewer()


@contextmanager
def hold_conversation(conversation_id: UUID) -> Iterator[None]:
    """Hold CONVERSATION_ID's lock for a whole question, across the commits that return its connection."""
    if conversation_id in _HELD.get():
        yield
        return
    lock = ConversationLock(conversation_id)
    lock.acquire()
    marker = _HELD.set(_HELD.get() | {conversation_id})
    try:
        yield
    finally:
        _HELD.reset(marker)
        lock.release()


@dataclass(frozen=True)
class ConversationIdentity:
    project_ids: frozenset[UUID]
    scope_modes: frozenset[str | None]
    creator_id: UUID | None
    selected_ids: frozenset[UUID]
    valid: bool
    deleted: bool


def conversation_identities(session: Session, ids: list[UUID]) -> dict[UUID, ConversationIdentity]:
    if not ids:
        return {}
    groups = defaultdict(list)
    rows = session.execute(select(
        ChatRecord.conversation_id, ChatRecord.project_id, ChatRecord.scope_mode,
        ChatRecord.created_by, ChatRecord.selected_document_version_ids,
        ChatRecord.document_version_id, ChatRecord.deleted_at,
    ).where(ChatRecord.conversation_id.in_(ids)))
    for row in rows:
        groups[row.conversation_id].append(row)
    result = {}
    for conversation_id, records in groups.items():
        projects = frozenset(row.project_id for row in records)
        modes = frozenset(row.scope_mode for row in records)
        creators = {row.created_by for row in records}
        selected = set()
        consistent = True
        for row in records:
            try:
                values = row.selected_document_version_ids
                # CHG-621 SCOPEALL621-002: a published record without versions asked the whole project.
                whole_project = row.scope_mode == "published" and row.document_version_id is None
                if not isinstance(values, list) or (not values and not whole_project):
                    raise ValueError("Missing fixed scope")
                versions = frozenset(UUID(str(value)) for value in values)
                selected.add(versions)
                if row.scope_mode == "document_staging":
                    consistent &= versions == frozenset({row.document_version_id})
                elif row.document_version_id is not None:
                    consistent &= versions == frozenset({row.document_version_id})
            except (TypeError, ValueError):
                consistent = False
        deleted = any(row.deleted_at is not None for row in records)
        creator = next(iter(creators)) if len(creators) == 1 else None
        result[conversation_id] = ConversationIdentity(
            project_ids=projects, scope_modes=modes, creator_id=creator,
            selected_ids=next(iter(selected)) if len(selected) == 1 else frozenset(),
            valid=(consistent and not deleted and len(projects) == 1 and len(modes) == 1
                   and modes <= {"published", "document_staging"} and creator is not None and len(selected) == 1),
            deleted=deleted,
        )
    return result


def lock_conversation(session: Session, conversation_id: UUID) -> None:
    """Lock CONVERSATION_ID until SESSION's transaction ends, unless this question already holds it."""
    if conversation_id in _HELD.get():
        return
    lock = ConversationLock(conversation_id)
    if any(held.key == lock.key for held in session.info.get(_SESSION_LOCKS, [])):
        return  # this transaction already holds it (re-entrant, as the transaction lock it replaces was)
    lock.acquire()
    try:
        session.connection()  # the transaction whose end releases the lock begins now
    except Exception:
        lock.release()
        raise
    locks = session.info.setdefault(_SESSION_LOCKS, [])
    locks.append(lock)
    if len(locks) == 1 and not session.info.get(_SESSION_LOCKS + ".listening"):
        session.info[_SESSION_LOCKS + ".listening"] = True
        event.listen(session, "after_transaction_end", _release_session_locks)


def _release_session_locks(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is not None:  # a savepoint, not the transaction the lock belongs to
        return
    for lock in session.info.pop(_SESSION_LOCKS, []):
        lock.release()


def validate_visible_identity(identity: ConversationIdentity, *, project_id: UUID, scope_mode: str,
                              document_version_id: UUID | None = None) -> None:
    if (identity.deleted or identity.project_ids != {project_id} or scope_mode not in identity.scope_modes
            or None in identity.scope_modes or not identity.scope_modes <= {"published", "document_staging"}):
        raise AppError("conversation_not_found", "Conversation was not found", status_code=404)
    if not identity.valid:
        raise AppError("conversation_identity_conflict", "Conversation identity is inconsistent", status_code=409)
    if scope_mode == "document_staging" and identity.selected_ids != {document_version_id}:
        raise AppError("conversation_not_found", "Conversation was not found", status_code=404)


def require_conversation_identity(session: Session, *, project_id: UUID, conversation_id: UUID,
                                  user_id: UUID, scope_mode: str, requested_ids: set[UUID] | None,
                                  unused_only: bool = False) -> ConversationIdentity | None:
    lock_conversation(session, conversation_id)
    identity = conversation_identities(session, [conversation_id]).get(conversation_id)
    if identity is None:
        return None
    document_version_id = next(iter(requested_ids)) if requested_ids and len(requested_ids) == 1 else None
    validate_visible_identity(identity, project_id=project_id, scope_mode=scope_mode,
                              document_version_id=document_version_id)
    if identity.creator_id != user_id:
        raise AppError("conversation_read_only", "Only the conversation creator may change it", status_code=403)
    if unused_only:
        raise AppError("conversation_identity_conflict", "Conversation identity is already used", status_code=409)
    if requested_ids is not None and identity.selected_ids != requested_ids:
        raise AppError("conversation_scope_locked", "Conversation scope is fixed after the first turn", status_code=409)
    return identity
