"""Large document-version payloads in their own table (CHG-591 ARTIF591-001), and the chat citation count (REFCOUNT591-001).

The document layout and the full source text used to live in `document_versions.chunk_strategy`, so every small
flag update rewrote them and every condition on the JSON decompressed them. They now live in
`document_version_artifacts`, one row per version.

Writers keep building the strategy dict as before: a `before_flush` hook moves these keys out of any new or changed
`DocumentVersion.chunk_strategy` into the version's artifact row, so nothing writes them to the JSON any more.
Readers that need them call `full_strategy(version)`, which adds the artifact row to the JSON. V082 (CHG-603
STRIP603-001) removed the JSON copies made before V078, so these keys are read from the artifact row only (READ603-001).
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.db.models import ChatRecord, Chunk, DocumentVersion, DocumentVersionArtifact

ARTIFACT_KEYS = ("document_layout", "source_text", "source_text_origin")


def full_strategy(version: DocumentVersion) -> dict:
    """`chunk_strategy` with the artifact payloads, which come from the artifact row (CHG-603 READ603-001).

    A payload stored in the JSON is never read. One this session put into `chunk_strategy` and has not flushed yet
    still counts until the flush hook moves it to the row; as before, a value in the row wins over it."""
    strategy = dict(version.chunk_strategy or {})
    stored = _stored_strategy(version, strategy)
    for key in ARTIFACT_KEYS:
        if key in stored and stored[key] == strategy.get(key):
            strategy.pop(key, None)
    row = version.artifacts
    if row is not None:
        for key in ARTIFACT_KEYS:
            value = getattr(row, key)
            if value is not None:
                strategy[key] = value
    return strategy


def _stored_strategy(version: DocumentVersion, current: dict) -> dict:
    """The `chunk_strategy` as last loaded from the database ({} for a version not stored yet)."""
    state = inspect(version)
    if state.transient or state.pending:
        return {}
    history = state.attrs.chunk_strategy.history
    if not history.has_changes():
        return current
    return dict(history.deleted[0] or {}) if history.deleted else {}


def _move_artifacts(session: Session, _context, _instances) -> None:
    for version in [*session.new, *session.dirty]:
        if not isinstance(version, DocumentVersion):
            continue
        # Only a loaded strategy can hold new payloads; a deferred or expired one was not changed in this session.
        strategy = inspect(version).dict.get("chunk_strategy")
        if not strategy or not any(key in strategy for key in ARTIFACT_KEYS):
            continue
        row = version.artifacts
        if row is None:
            row = DocumentVersionArtifact(project_id=version.project_id)
            version.artifacts = row
        for key in ARTIFACT_KEYS:
            if key in strategy:
                setattr(row, key, strategy[key])
        row.updated_at = datetime.now(UTC)
        version.chunk_strategy = {key: value for key, value in strategy.items() if key not in ARTIFACT_KEYS}


def _normalize_display_markdown(session: Session, _context, _instances) -> None:
    """CHG-602 COPY602-003: store only the flag when the display markdown equals the raw markdown without trailing newlines."""
    for chunk in [*session.new, *session.dirty]:
        if not isinstance(chunk, Chunk):
            continue
        if chunk.display_markdown_same:
            history = inspect(chunk).attrs.markdown_content.history
            if history.deleted:
                # The raw markdown changed but the display markdown was not set: keep what it showed before.
                old = history.deleted[0]
                chunk.display_markdown_stored = old.rstrip("\n") if old is not None else None
                chunk.display_markdown_same = False
            elif chunk.display_markdown_stored is not None:
                chunk.display_markdown_stored = None
        stored, raw = chunk.display_markdown_stored, chunk.markdown_content
        if not chunk.display_markdown_same and stored is not None and raw is not None and stored == raw.rstrip("\n"):
            chunk.display_markdown_stored = None
            chunk.display_markdown_same = True


def _count_chat_references(_mapper, _connection, record: ChatRecord) -> None:
    """CHG-591 REFCOUNT591-001 (D591-07): every writer stores len(reference_docs) with the record."""
    record.reference_count = len(record.reference_docs or [])


event.listen(Session, "before_flush", _move_artifacts)
event.listen(Session, "before_flush", _normalize_display_markdown)
event.listen(ChatRecord, "before_insert", _count_chat_references)
event.listen(ChatRecord, "before_update", _count_chat_references)
