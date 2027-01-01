from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import AppError, error_code
from app.db.models import Chunk, Document, DocumentVersion, EmbeddingBuild, OutboxEvent, Project
from app.domain.embeddings import embed_chunks, load_staging_embeddings
from app.domain.extraction_pipeline import LiveOpenSearchStagingIndexAdapter, _graph_preview_artifact
from app.domain.graph_reconciliation import Neo4jProjectionStore, clear_zero_candidate_chunks
from app.domain.embedding_attempts import require_no_pending_embedding_attempt, attempt_stop_code, attempt_block_reason


ARTIFACT_METADATA_KEY = "chunk_artifacts"
RECONCILIATION_TOPIC = "chunk.artifacts.reconcile"


def lock_chunk_write_scope(session: Session, version: DocumentVersion, *, allow_pending_attempt: bool = False) -> tuple[Project | None, Document | None, DocumentVersion | None]:
    """Enter before changing rows: governance parents precede the version fence.

    Do not autoflush a pending Version update ahead of its Project lock. Callers
    invoke this at entry, not after preparing mutations; refreshed rows are the
    authoritative scope after a wait. Authorization remains with the caller.
    """
    project_id, document_id, version_id = version.project_id, version.document_id, version.id
    with session.no_autoflush:
        project = session.scalar(select(Project).where(Project.id == project_id)
            .with_for_update().execution_options(populate_existing=True))
        document = session.scalar(select(Document).where(Document.id == document_id, Document.project_id == project_id)
            .with_for_update().execution_options(populate_existing=True))
        current = session.scalar(select(DocumentVersion).where(DocumentVersion.id == version_id,
            DocumentVersion.project_id == project_id, DocumentVersion.document_id == document_id)
            .with_for_update().execution_options(populate_existing=True))
    if current is not None and not allow_pending_attempt:
        require_no_pending_embedding_attempt(current)
    return project, document, current


def chunk_artifact_state(version: DocumentVersion, active_chunk_count: int, *, session: Session,
                         chunks: list[Chunk] | None = None) -> tuple[str, bool, str | None]:
    stop_code = attempt_stop_code(version)
    if stop_code:
        reason = attempt_block_reason(version)
        return "running" if reason == "embedding_build_in_progress" else "failed", False, reason
    if active_chunk_count == 0:
        return "chunks_required", False, "chunks_required"
    if version.status in {"queued", "processing", "failed"}:
        state = {"queued": "queued", "processing": "running", "failed": "failed"}[version.status]
        return state, False, "chunk_artifacts_not_ready"
    status = str(_metadata(version).get("status") or "")
    if status and status not in {"ready", "queued", "running", "failed", "invalidated", "chunks_required"}:
        return "failed", False, "chunk_artifacts_not_ready"
    if status in {"queued", "running", "failed", "invalidated", "chunks_required"}:
        return "failed" if status == "invalidated" else status, False, _metadata(version).get("error_code") or "chunk_artifacts_not_ready"
    if version.published_at is not None or version.status in {"active", "inactive", "publishing", "production_indexing", "graph_syncing"}:
        return "failed", False, "published_scope_required"
    project = session.get(Project, version.project_id)
    document = session.get(Document, version.document_id)
    if project is None or project.status != "active" or document is None or document.is_deleted or document.status == "deleted":
        return "failed", False, "retrieval_scope_denied"
    # CHG-575 PERF575-003: one verification per version and transaction (same rule as CHG-523 D523-03);
    # every check above still runs on each call.
    if chunk_artifacts_verified(session, version):
        return "ready", True, None
    try:
        with session.no_autoflush:
            if chunks is None:
                chunks = _active_chunks(session, version.id)
            batch = load_staging_embeddings(session, project=project, version=version, chunks=chunks)
            LiveOpenSearchStagingIndexAdapter(get_settings()).verify_existing_chunks(
                project=project, document=document, version=version, chunks=chunks, vectors=batch.vectors, profile=batch.profile)
    except AppError as exc:
        return "failed", False, exc.code
    _remember_verified(session, version)
    return "ready", True, None


def require_ready_chunk_artifacts(session: Session, version: DocumentVersion) -> None:
    # CHG-523 RETLOAD523-003: the active chunks are read once per verification.
    chunks = _active_chunks(session, version.id)
    count = len(chunks)
    status, allowed, reason = chunk_artifact_state(version, count, session=session, chunks=chunks)
    if count == 0:
        raise AppError("chunks_required", "At least one active chunk is required", status_code=409)
    if not allowed:
        raise AppError("chunk_artifacts_not_ready", "Chunk artifacts are not ready", status_code=409, details={"status": status, "reason_code": reason})
    _remember_verified(session, version)


_VERIFIED_KEY = "chunk_artifacts_verified"


def _remember_verified(session: Session, version: DocumentVersion) -> None:
    """CHG-523 D523-03: remember a successful verification for the current database transaction only."""
    transaction = session.get_transaction()
    record = session.info.get(_VERIFIED_KEY)
    if record is None or record[0] is not transaction:
        record = (transaction, {})
        session.info[_VERIFIED_KEY] = record
    record[1][version.id] = version.lock_version


def chunk_artifacts_verified(session: Session, version: DocumentVersion) -> bool:
    """True when this transaction already verified this version at its current lock_version."""
    record = session.info.get(_VERIFIED_KEY)
    transaction = session.get_transaction()
    return (record is not None and transaction is not None and record[0] is transaction
            and record[1].get(version.id) == version.lock_version)


def queue_chunk_artifact_reconciliation(session: Session, version: DocumentVersion, *, actor_user_id: UUID | None) -> OutboxEvent:
    require_no_pending_embedding_attempt(version)
    chunks = _active_chunks(session, version.id)
    revision = version.lock_version
    current = _metadata(version)
    if int(current.get("revision") or -1) == revision and current.get("status") in {"queued", "running"}:
        existing_id = _uuid(current.get("outbox_event_id"))
        existing = session.get(OutboxEvent, existing_id) if existing_id else None
        if existing is not None:
            return existing
    now = datetime.now(UTC)
    project = session.scalar(select(Project).where(Project.id == version.project_id).with_for_update())
    if project is None or project.status != "active":
        raise AppError("project_archived", "Archived projects cannot reconcile chunk artifacts", status_code=409)
    event = OutboxEvent(
        id=uuid4(), topic=RECONCILIATION_TOPIC, aggregate_type="document_version", aggregate_id=version.id,
        project_id=version.project_id, project_generation=project.work_generation,
        payload={"document_version_id": str(version.id), "revision": revision, "project_id": str(version.project_id), "project_generation": project.work_generation}, status="pending", attempts=0,
        available_at=now, created_at=now,
    )
    session.add(event)
    version.chunk_strategy = {
        **(version.chunk_strategy or {}),
        ARTIFACT_METADATA_KEY: {
            "revision": revision,
            "status": "queued" if chunks else "chunks_required",
            "outbox_event_id": str(event.id),
            "requested_by": str(actor_user_id) if actor_user_id else None,
            "requested_at": now.isoformat(),
            "project_generation": project.work_generation,
            "error_code": None,
        },
    }
    for build in session.scalars(select(EmbeddingBuild).where(
        EmbeddingBuild.document_version_id == version.id,
        EmbeddingBuild.status.in_(("completed", "staged")),
    )):
        build.status = "invalidated"
    return event


def execute_chunk_artifact_reconciliation(session: Session, version_id: UUID, settings: Settings) -> None:
    version = session.get(DocumentVersion, version_id)
    if version is None:
        return
    if not _active_chunks(session, version_id):
        try:
            # GRAPHLOCK640-001: clearing the graph below needs Neo4j; wait for it before locking the project.
            Neo4jProjectionStore(settings).wait_until_available()
        except AppError:
            pass  # still down: the locked attempt below fails quickly and records it
    project, document, version = lock_chunk_write_scope(session, version, allow_pending_attempt=True)
    if version is None:
        return
    initial_metadata = _metadata(version)
    stop_code = attempt_stop_code(version)
    if stop_code:
        # A live dispatch and an interrupted dispatch are both non-replayable.
        # Only the original worker may persist its matching result.
        return
    attempt = initial_metadata.get("embedding_attempt")
    if isinstance(attempt, dict) and attempt.get("phase") == "failed":
        return
    revision = int(initial_metadata.get("revision") or version.lock_version)
    if revision != version.lock_version:
        return
    if initial_metadata.get("status") == "ready" or (initial_metadata.get("status") == "chunks_required" and initial_metadata.get("reconciled_at")):
        return
    if project is None or document is None or document.is_deleted or document.status == "deleted":
        _mark_failed(session, version, revision, "chunk_artifact_scope_missing")
        session.commit()
        return
    expected_generation = int(initial_metadata.get("project_generation") or 0)
    if project.status != "active" or project.work_generation != expected_generation:
        _mark_failed(session, version, revision, "project_archived")
        session.commit()
        return
    chunks = _active_chunks(session, version.id)
    expected_chunk_ids = [chunk.id for chunk in chunks]
    _set_status(version, revision, "running" if chunks else "chunks_required")
    session.flush()
    staging = LiveOpenSearchStagingIndexAdapter(settings)
    try:
        session.refresh(project)
        if project.status != "active" or project.work_generation != expected_generation:
            raise AppError("project_archived", "Archived projects cannot write chunk artifacts", status_code=409)
        if not chunks:
            clear_zero_candidate_chunks(session, settings, version)
            staging.delete_version(project_id=project.id, version_id=version.id)
            result = None
        else:
            batch = embed_chunks(session, project=project, version=version, chunks=chunks, settings=settings, durable_reconciliation=True)
            # A successful paid result must survive an external index failure.
            # A later retry loads this exact completed build without replaying
            # the Provider; current configuration compatibility still applies.
            completed_build_id = str(batch.build.id)
            version.chunk_strategy = {**version.chunk_strategy, ARTIFACT_METADATA_KEY: {
                **_metadata(version), "embedding_build_id": completed_build_id}}
            session.commit()
            _project, _document, current = lock_chunk_write_scope(session, version, allow_pending_attempt=True)
            session.refresh(project)
            if (current is None or current.lock_version != revision or project.status != "active"
                or project.work_generation != expected_generation
                or [chunk.id for chunk in _active_chunks(session, version_id)] != expected_chunk_ids):
                session.rollback()
                return
            result = staging.write_chunks(project=project, document=document, version=version, chunks=chunks, vectors=batch.vectors, profile=batch.profile)
            batch.build.status = "staged"
            batch.build.index_name = result.index_name
    except Exception as exc:  # noqa: BLE001 - store only a safe failure code
        session.rollback()
        # Reacquire the fence after rollback: a newer edit may have committed
        # while an external write failed. Never stamp its revision as failed.
        current = session.get(DocumentVersion, version_id)
        if current is not None:
            _project, _document, current = lock_chunk_write_scope(session, current, allow_pending_attempt=True)
        if current is not None and current.lock_version == revision:
            _mark_failed(session, current, revision, error_code(exc, "chunk_artifact_reconciliation_failed"))
            session.commit()
        raise
    session.flush()
    session.expire(version)
    current = session.get(DocumentVersion, version_id)
    current_chunks = _active_chunks(session, version_id)
    session.refresh(project)
    if current is None or current.lock_version != revision or project.status != "active" or project.work_generation != expected_generation or [chunk.id for chunk in current_chunks] != expected_chunk_ids:
        session.rollback()
        return
    if current_chunks:
        current.extraction_artifact_uri = f"opensearch://{result.index_name}" if result is not None else None
        current.chunk_strategy = {**(current.chunk_strategy or {}), "graph_preview": _graph_preview_artifact(session, project, document, current, current_chunks)}
        _set_status(current, revision, "ready")
    else:
        current.extraction_artifact_uri = None
        current.embedding_model_id = None
        current.embedding_profile_id = None
        current.chunk_strategy = {**(current.chunk_strategy or {}), "graph_preview": _graph_preview_artifact(session, project, document, current, [])}
        _set_status(current, revision, "chunks_required")
    completed_metadata = _metadata(current)
    current.chunk_strategy = {**(current.chunk_strategy or {}), ARTIFACT_METADATA_KEY: {
        **completed_metadata, "reconciled_at": datetime.now(UTC).isoformat(),
    }}
    session.commit()


def _active_chunks(session: Session, version_id: UUID) -> list[Chunk]:
    return list(session.scalars(select(Chunk).where(
        Chunk.document_version_id == version_id, Chunk.status == "active",
    ).order_by(Chunk.chunk_index, Chunk.created_at)))


def _metadata(version: DocumentVersion) -> dict[str, Any]:
    value = (version.chunk_strategy or {}).get(ARTIFACT_METADATA_KEY)
    return dict(value) if isinstance(value, dict) else {}


def _set_status(version: DocumentVersion, revision: int, status: str) -> None:
    metadata = _metadata(version)
    if int(metadata.get("revision") or revision) != revision:
        return
    version.chunk_strategy = {**(version.chunk_strategy or {}), ARTIFACT_METADATA_KEY: {
        **metadata, "revision": revision, "status": status, "error_code": None,
        "updated_at": datetime.now(UTC).isoformat(),
    }}


def _mark_failed(session: Session, version: DocumentVersion, revision: int, error_code: str) -> None:
    metadata = _metadata(version)
    if int(metadata.get("revision") or revision) != revision:
        return
    version.chunk_strategy = {**(version.chunk_strategy or {}), ARTIFACT_METADATA_KEY: {
        **metadata, "revision": revision, "status": "failed", "error_code": error_code,
        "updated_at": datetime.now(UTC).isoformat(),
    }}
    session.flush()


def _uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None
