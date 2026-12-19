"""CHG-511 B-084, CHG-610 B-237: rebuild a project's vectors with a new Embedding model.

Order: estimate in the background (RBEST610-001) -> consent on that estimate (RBEST610-002) -> lock the project for
writes -> build new vectors beside the old ones, one version at a time (D511-01) -> switch which build every version
uses in one transaction, without touching chunk rows (RBSWITCH610-001) -> backfill the chunk columns in batches
(RBFILL610-001) -> delete the old vectors (D511-07). Questions keep working throughout (RBQA610-001, D610-02). A
failure puts the project back on its previous model and keeps the new vectors for a retry (RBKEEP610-001). Only one
run may be open in the whole system (REEMB511-010 of CHG-511).
"""
from __future__ import annotations

import json
import re
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, load_only

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import (ActiveVersionManifest, AIModel, Chunk, Document, DocumentContentUpdate, DocumentVersion, EmbeddingBuild,
                           EmbeddingBuildVector, EmbeddingProfile, OutboxEvent, PipelineRun, Project,
                           ProjectEmbeddingRebuildEstimate, ProjectEmbeddingRebuildRun, ProjectEmbeddingRebuildTarget, User)
from app.domain.retrieval_text import embedding_content_hash
from app.domain.vector_checksum import vector_checksum
from app.services.audit import add_audit

TOPIC = "project.embedding_rebuild.requested"
ESTIMATE_TOPIC = "project.embedding_rebuild.estimate.requested"
OPEN_STATUSES = ("queued", "running")
LEASE = timedelta(minutes=30)
ESTIMATE_LEASE = timedelta(minutes=10)
ESTIMATE_VALID = timedelta(hours=1)  # D610-07
ESTIMATE_STEP = 500  # D610-06: versions estimated per committed step
FILL_BATCH = 5000  # D610-06: chunks backfilled per committed batch
BUILD_PAGE = 100
MAX_SWITCH_ROUNDS = 3  # RBREDO610-001
INCOMPATIBLE_LIST_LIMIT = 100
TARGET_RETENTION = timedelta(days=1)
# REEMB511-009 (CHG-511): versions in review or being published and versions still being processed block a change.
REVIEW_STATUSES = {"pending_manager_review", "pending_owner_review", "approved", "publishing", "production_indexing", "graph_syncing"}
PROCESSING_STATUSES = {"queued", "processing", "ready_for_extraction"}
# D511-12: the unpublished versions that already have vectors and a staging index.
UNPUBLISHED_WITH_VECTORS = ("submission_ready", "review_rejected", "review_cancelled")
LIVE_BUILD_STATUSES = ("completed", "staged", "published")
PENDING_BUILD = "rebuild_pending"
DISCARDED_BUILD = "rebuild_discarded"
Target = ProjectEmbeddingRebuildTarget
Estimate = ProjectEmbeddingRebuildEstimate
# RBQA610-001: set by the question entries (asking, and feedback on an answer) for the rest of their request.
QUESTION_REQUEST: ContextVar[bool] = ContextVar("embedding_rebuild_question_request", default=False)


def mark_question_request() -> None:
    """Called first by a question entry: its project checks let it through while the project rebuilds."""
    QUESTION_REQUEST.set(True)


class _View:
    """Read-only stand-in that overrides a few attributes; writers read the new values, the row stays unchanged."""

    def __init__(self, row: Any, **overrides: Any) -> None:
        object.__setattr__(self, "_row", row)
        object.__setattr__(self, "_overrides", overrides)

    def __getattr__(self, name: str) -> Any:
        overrides = object.__getattribute__(self, "_overrides")
        return overrides[name] if name in overrides else getattr(object.__getattribute__(self, "_row"), name)


# --- lock and status -------------------------------------------------------------------------------------------

def open_run(session: Session, *, project_id: UUID | None = None) -> ProjectEmbeddingRebuildRun | None:
    query = select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.status.in_(OPEN_STATUSES))
    if project_id is not None:
        query = query.where(ProjectEmbeddingRebuildRun.project_id == project_id)
    return session.scalar(query.limit(1))


def require_project_not_rebuilding(session: Session, project_id: UUID) -> None:
    """Every write of a project waits for its rebuild (REEMB511-004 of CHG-511; questions excepted, RBQA610-001)."""
    if open_run(session, project_id=project_id) is not None:
        raise AppError("project_embedding_rebuild_running", "This project's vectors are being rebuilt; try again when it finishes",
                       status_code=409, details={"project_id": str(project_id)})


def guard_request(session: Session, project_id: UUID, *, questions: bool = False) -> None:
    """Inside an HTTP request, anything but a read waits for the project's rebuild; questions do not (RBQA610-001)."""
    from app.core.middleware import READ_METHODS, REQUEST_METHOD
    method = REQUEST_METHOD.get()
    if method is not None and method not in READ_METHODS and not (questions or QUESTION_REQUEST.get()):
        require_project_not_rebuilding(session, project_id)


def require_source_not_backfilling(session: Session, project_id: UUID) -> None:
    """D610-04: a reference copies chunk evidence that matches its version only once the backfill has finished."""
    run = open_run(session, project_id=project_id)
    if run is not None and run.phase in ("switching", "backfilling"):
        raise AppError("project_embedding_rebuild_running", "The source project's vectors are being rebuilt; try again when it finishes",
                       status_code=409, details={"project_id": str(project_id)})


def require_no_open_rebuild(session: Session, *, visible_project_ids: set[UUID] | None) -> None:
    """REEMB511-010 (CHG-511): a new Embedding change waits for any open rebuild in the system."""
    run = open_run(session)
    if run is None:
        return
    details: dict[str, object] = {}
    if visible_project_ids is None or run.project_id in visible_project_ids:
        project = session.get(Project, run.project_id)
        details = {"project_id": str(run.project_id), "project_name": project.name if project else None}
    raise AppError("embedding_rebuild_in_progress", "Another project's vectors are being rebuilt", status_code=409, details=details)


def latest_run(session: Session, project_id: UUID) -> ProjectEmbeddingRebuildRun | None:
    return session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.project_id == project_id)
                          .order_by(ProjectEmbeddingRebuildRun.queued_at.desc()).limit(1))


def run_view(session: Session, run: ProjectEmbeddingRebuildRun | None, *, include_project: bool = True) -> dict[str, object] | None:
    if run is None:
        return None
    requester = session.get(User, run.requested_by)
    project = session.get(Project, run.project_id) if include_project else None
    return {
        "id": run.id, "project_id": run.project_id, "project_name": project.name if project else None,
        "status": run.status, "from_model_id": run.from_model_id, "to_model_id": run.to_model_id,
        "total_versions": run.total_versions, "done_versions": run.done_versions,
        "requested_by_name": (requester.display_name or requester.username) if requester else None,
        "request_source": run.request_source, "queued_at": run.queued_at, "started_at": run.started_at,
        "completed_at": run.completed_at, "error_code": run.error_code, "estimate": run.estimate or {},
        # RBPROG610-001
        "phase": run.phase, "filled_chunks": run.filled_chunks or 0, "total_chunks": run.total_chunks or 0,
    }


# --- scope and preconditions -----------------------------------------------------------------------------------

# D610-12 / D511-04 / D511-12: each document's published version and its newest unpublished version that already
# has vectors, when they were built with another model. Older history versions are left alone.
_PUBLISHED_TARGETS = """
SELECT v.id AS version_id, m.document_id AS document_id, 'published' AS kind,
       v.embedding_model_id AS old_model_id, v.embedding_profile_id AS old_profile_id
FROM active_version_manifests m
JOIN document_versions v ON v.id = m.document_version_id
JOIN documents d ON d.id = m.document_id
WHERE m.project_id = :project AND d.is_deleted = false AND v.status = 'active'
  AND v.embedding_profile_id IS NOT NULL AND v.embedding_model_id IS DISTINCT FROM :model
"""
_STAGING_TARGETS = """
SELECT n.id AS version_id, n.document_id AS document_id, 'staging' AS kind,
       n.embedding_model_id AS old_model_id, n.embedding_profile_id AS old_profile_id
FROM document_versions n
JOIN documents d ON d.id = n.document_id
WHERE n.project_id = :project AND n.status IN ('submission_ready', 'review_rejected', 'review_cancelled')
  AND d.is_deleted = false AND n.embedding_profile_id IS NOT NULL AND n.embedding_model_id IS DISTINCT FROM :model
  AND NOT EXISTS (SELECT 1 FROM document_versions o WHERE o.document_id = n.document_id AND o.id <> n.id
                  AND o.status NOT IN ('active', 'inactive')
                  AND (o.version_major, o.extraction_revision, o.created_at) > (n.version_major, n.extraction_revision, n.created_at))
  AND NOT EXISTS (SELECT 1 FROM active_version_manifests m JOIN document_versions a ON a.id = m.document_version_id
                  WHERE m.document_id = n.document_id AND a.status = 'active' AND n.created_at < a.created_at)
  AND NOT EXISTS (SELECT 1 FROM staging_retention_jobs j WHERE j.document_version_id = n.id AND j.expires_at <= now())
  AND EXISTS (SELECT 1 FROM embedding_builds b WHERE b.document_version_id = n.id
              AND b.embedding_profile_id = n.embedding_profile_id AND b.status IN ('completed', 'staged', 'published'))
"""
_TARGETS = f"{_PUBLISHED_TARGETS} UNION ALL {_STAGING_TARGETS}"
_DIGEST = "count(*) AS n, coalesce(sum(hashtextextended(version_id::text, 0)::numeric), 0) AS s"


def rebuild_required(session: Session, project_id: UUID, to_model_id: UUID) -> bool:
    params = {"project": project_id, "model": to_model_id}
    return bool(session.scalar(text(f"SELECT EXISTS ({_PUBLISHED_TARGETS} LIMIT 1)"), params)
                or session.scalar(text(f"SELECT EXISTS ({_STAGING_TARGETS} LIMIT 1)"), params))


def current_digest(session: Session, project_id: UUID, to_model_id: UUID) -> str:
    """D610-08: the target list as a count and an order-free hash sum, computed in the database."""
    row = session.execute(text(f"SELECT {_DIGEST} FROM ({_TARGETS}) t"), {"project": project_id, "model": to_model_id}).one()
    return f"{row.n}:{row.s}"


def blocking_documents(session: Session, project_id: UUID) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """REEMB511-009 (CHG-511): (documents in review, documents still processing)."""
    def rows(where) -> list[dict[str, object]]:
        found = session.execute(select(Document.id, Document.title).join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(Document.project_id == project_id, Document.is_deleted.is_(False), where).distinct()).all()
        return [{"document_id": str(row.id), "title": row.title} for row in found]
    reviews = rows(DocumentVersion.status.in_(REVIEW_STATUSES))
    processing = rows(DocumentVersion.status.in_(PROCESSING_STATUSES)
        | DocumentVersion.id.in_(select(PipelineRun.document_version_id).where(PipelineRun.status.in_(("queued", "running", "processing"))))
        | DocumentVersion.id.in_(select(DocumentContentUpdate.document_version_id).where(DocumentContentUpdate.status.in_(("queued", "running", "cancelling")))))
    return reviews, processing


# --- background estimate (RBEST610-001) ----------------------------------------------------------------------------

def estimate_view(estimate: Estimate | None) -> dict[str, object] | None:
    if estimate is None:
        return None
    expires = estimate.completed_at + ESTIMATE_VALID if estimate.status == "ready" and estimate.completed_at else None
    return {"id": estimate.id, "status": estimate.status, "done_versions": estimate.done_versions,
            "total_versions": estimate.total_versions, "error_code": estimate.error_code, "expires_at": expires}


def _fresh(estimate: Estimate | None, now: datetime) -> bool:
    if estimate is None:
        return False
    if estimate.status in OPEN_STATUSES:
        return True
    return estimate.status == "ready" and estimate.completed_at is not None and estimate.completed_at > now - ESTIMATE_VALID


def request_estimate(session: Session, project: Project, to_model: AIModel, actor_user_id: UUID) -> Estimate:
    """Return the open or still valid estimate of this project and model, or queue a new one (the caller commits)."""
    now = datetime.now(UTC)

    def latest() -> Estimate | None:
        return session.scalar(select(Estimate).where(Estimate.project_id == project.id, Estimate.to_model_id == to_model.id)
                              .order_by(Estimate.created_at.desc()).limit(1))
    found = latest()
    used = found is not None and session.scalar(select(ProjectEmbeddingRebuildRun.id).where(
        ProjectEmbeddingRebuildRun.estimate_id == found.id).limit(1)) is not None
    # D610-08: a finished estimate whose documents have changed since is replaced at once, not after it expires.
    if _fresh(found, now) and not used and (found.status != "ready"
                                            or found.target_digest == current_digest(session, project.id, to_model.id)):
        return found
    estimate = Estimate(id=uuid4(), project_id=project.id, to_model_id=to_model.id, status="queued", requested_by=actor_user_id,
                        created_at=now, result={}, selected=False, total_versions=0, done_versions=0, target_count=0, attempt=0)
    try:
        with session.begin_nested():
            session.add(estimate)
            session.flush()
    except IntegrityError:  # another request queued one between the read and the insert
        return latest()
    session.add(OutboxEvent(id=uuid4(), topic=ESTIMATE_TOPIC, aggregate_type="project_embedding_rebuild_estimate", aggregate_id=estimate.id,
        project_id=project.id, project_generation=project.work_generation,
        payload={"estimate_id": str(estimate.id), "project_id": str(project.id), "project_generation": project.work_generation},
        status="pending", attempts=0, available_at=now, created_at=now))
    return estimate


def execute_rebuild_estimate(factory, *, estimate_id: UUID, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    with factory() as session:
        estimate = session.scalar(select(Estimate).where(Estimate.id == estimate_id).with_for_update())
        now = datetime.now(UTC)
        if estimate is None or estimate.status not in OPEN_STATUSES:
            return
        if estimate.status == "running" and estimate.lease_expires_at is not None and estimate.lease_expires_at > now:
            return
        token = uuid4()
        estimate.status, estimate.lease_token, estimate.lease_expires_at = "running", token, now + ESTIMATE_LEASE
        estimate.started_at, estimate.attempt = estimate.started_at or now, estimate.attempt + 1
        session.commit()
    try:
        with factory() as session:
            estimate = _claimed_estimate(session, estimate_id, token)
            if not estimate.selected:
                session.execute(delete(Target).where(Target.estimate_id == estimate_id))
                inserted = session.execute(text(
                    "INSERT INTO project_embedding_rebuild_targets (estimate_id, version_id, document_id, kind, old_model_id, old_profile_id) "
                    f"SELECT :estimate, t.version_id, t.document_id, t.kind, t.old_model_id, t.old_profile_id FROM ({_TARGETS}) t"),
                    {"estimate": estimate_id, "project": estimate.project_id, "model": estimate.to_model_id})
                estimate.total_versions, estimate.selected = inserted.rowcount or 0, True
            session.commit()
        cache: dict[str, Any] = {}
        while True:
            with factory() as session:
                estimate = _claimed_estimate(session, estimate_id, token)
                model = session.get(AIModel, estimate.to_model_id)
                rows = list(session.scalars(select(Target).where(Target.estimate_id == estimate_id, Target.estimated.is_(False))
                                            .order_by(Target.version_id).limit(ESTIMATE_STEP)))
                if not rows:
                    session.commit()
                    break
                for target in rows:
                    _estimate_target(session, target, model, settings, cache)
                estimate.done_versions = min(estimate.total_versions, estimate.done_versions + len(rows))
                estimate.lease_expires_at = datetime.now(UTC) + ESTIMATE_LEASE
                session.commit()
        with factory() as session:
            estimate = _claimed_estimate(session, estimate_id, token)
            _finish_estimate(session, estimate)
            session.commit()
    except Exception as exc:
        if isinstance(exc, AppError) and exc.code == "embedding_rebuild_lease_lost":
            return
        with factory() as session:
            estimate = session.scalar(select(Estimate).where(Estimate.id == estimate_id).with_for_update())
            if estimate is not None and estimate.status in OPEN_STATUSES:
                estimate.status, estimate.completed_at = "failed", datetime.now(UTC)
                estimate.error_code = (exc.code if isinstance(exc, AppError) else "embedding_rebuild_estimate_failed")[:100]
                estimate.lease_token = estimate.lease_expires_at = None
                session.commit()


def _claimed_estimate(session: Session, estimate_id: UUID, token: UUID) -> Estimate:
    estimate = session.scalar(select(Estimate).where(Estimate.id == estimate_id).with_for_update())
    if estimate is None or estimate.status != "running" or estimate.lease_token != token:
        raise AppError("embedding_rebuild_lease_lost", "The estimate was taken over", status_code=409)
    return estimate


def _active_chunks(session: Session, version_id: UUID) -> list[Chunk]:
    return list(session.scalars(select(Chunk).where(Chunk.document_version_id == version_id, Chunk.status == "active")
                                .order_by(Chunk.chunk_index)))


def _model_contract(model: AIModel, settings: Settings, cache: dict[str, Any]):
    """The new model's input contract, resolved once; an AppError is remembered and raised again."""
    from app.domain.embedding_capacity import resolve_input_contract
    if "contract" not in cache:
        try:
            cache["contract"] = resolve_input_contract(model, settings)
        except AppError as exc:
            cache["contract"] = exc
    if isinstance(cache["contract"], AppError):
        raise cache["contract"]
    return cache["contract"]


def _estimate_target(session: Session, target: Target, model: AIModel, settings: Settings, cache: dict[str, Any]) -> None:
    from app.domain.embeddings import estimated_tokens
    chunks = _active_chunks(session, target.version_id)
    target.chunk_count = len(chunks)
    tokens = sum(estimated_tokens(chunk.retrieval_text or "") for chunk in chunks)
    # D511-13: a chunk longer than the new model accepts needs reprocessing, not a rebuild.
    contract = None
    if any((chunk.chunk_strategy or {}).get("embedding_input_contract") for chunk in chunks):
        try:
            contract = _model_contract(model, settings, cache)
        except AppError:
            target.incompatible_reason = "model_capacity_unavailable"
        if contract is not None and any(contract.counter.count((chunk.retrieval_text or "").strip()) > contract.limit for chunk in chunks):
            target.incompatible_reason = "chunk_too_large"
    kept = session.scalar(select(EmbeddingBuild).join(EmbeddingProfile, EmbeddingProfile.id == EmbeddingBuild.embedding_profile_id)
        .where(EmbeddingBuild.document_version_id == target.version_id, EmbeddingBuild.status == PENDING_BUILD,
               EmbeddingProfile.model_id == model.id).order_by(EmbeddingBuild.created_at.desc()).limit(1))
    if kept is not None and chunks and target.incompatible_reason is None and _kept_matches(session, kept, target, chunks, model, contract):
        target.reusable_build_id, tokens = kept.id, 0  # RBKEEP610-001: only what has to be generated again is counted.
    target.estimated_tokens, target.estimated = tokens, True


def _kept_matches(session: Session, build: EmbeddingBuild, target: Target, chunks: list[Chunk], model: AIModel, contract) -> bool:
    """D610-09: same version, same model, same chunk ids in order and the same content fingerprint."""
    from app.domain.embeddings import _content_fingerprint, resolve_embedding_retrieval_text
    ids = list(session.scalars(select(EmbeddingBuildVector.chunk_id).where(EmbeddingBuildVector.embedding_build_id == build.id)
                               .order_by(EmbeddingBuildVector.chunk_index)))
    if ids != [chunk.id for chunk in chunks]:
        return False
    profile = session.get(EmbeddingProfile, build.embedding_profile_id)
    old_model = session.get(AIModel, target.old_model_id) if target.old_model_id else None
    old_profile = session.get(EmbeddingProfile, target.old_profile_id) if target.old_profile_id else None
    try:
        texts = [resolve_embedding_retrieval_text(chunk, model=old_model, profile=old_profile) for chunk in chunks]
    except AppError:
        return False
    views = [_View(chunk, **_new_chunk_values(chunk, text_, model, profile.vector_dimension, contract))
             for chunk, text_ in zip(chunks, texts, strict=True)]
    return _content_fingerprint(model, views, texts) == build.content_fingerprint


def _finish_estimate(session: Session, estimate: Estimate) -> None:
    row = session.execute(text(
        "SELECT count(*) AS versions, count(DISTINCT document_id) AS documents, coalesce(sum(chunk_count), 0) AS chunks, "
        "coalesce(sum(estimated_tokens), 0) AS tokens, count(reusable_build_id) AS reusable, "
        "count(DISTINCT document_id) FILTER (WHERE incompatible_reason IS NOT NULL) AS incompatible, "
        f"{_DIGEST} FROM project_embedding_rebuild_targets WHERE estimate_id = :e"), {"e": estimate.id}).one()
    incompatible = session.execute(text(
        "SELECT DISTINCT ON (t.document_id) t.document_id, t.incompatible_reason, d.title FROM project_embedding_rebuild_targets t "
        "JOIN documents d ON d.id = t.document_id WHERE t.estimate_id = :e AND t.incompatible_reason IS NOT NULL "
        "ORDER BY t.document_id LIMIT :limit"), {"e": estimate.id, "limit": INCOMPATIBLE_LIST_LIMIT}).all()
    estimate.result = {
        "document_count": int(row.documents), "version_count": int(row.versions), "chunk_count": int(row.chunks),
        "estimated_tokens": int(row.tokens), "estimate_method": "local_token_count",
        "reusable_version_count": int(row.reusable), "incompatible_document_count": int(row.incompatible),
        "incompatible_documents": [{"document_id": str(item.document_id), "reason": item.incompatible_reason, "title": item.title}
                                   for item in incompatible],
    }
    estimate.target_count, estimate.target_digest = int(row.n), f"{row.n}:{row.s}"
    estimate.status, estimate.completed_at, estimate.done_versions = "ready", datetime.now(UTC), estimate.total_versions
    estimate.lease_token = estimate.lease_expires_at = None


def rebuild_plan(session: Session, project: Project, to_model: AIModel, *, visible_project_ids: set[UUID] | None,
                 actor_user_id: UUID | None = None) -> dict[str, object]:
    """What the confirmation dialog shows for an Embedding change of one project (RBEST610-001)."""
    reviews, processing = blocking_documents(session, project.id)
    other = open_run(session)
    other_name = None
    if other is not None and (visible_project_ids is None or other.project_id in visible_project_ids):
        other_project = session.get(Project, other.project_id)
        other_name = other_project.name if other_project else None
    required = rebuild_required(session, project.id, to_model.id)
    estimate = job = None
    if required and actor_user_id is not None and not reviews and not processing and other is None:
        found = request_estimate(session, project, to_model, actor_user_id)
        job = estimate_view(found)
        if found.status == "ready":
            estimate, required = found.result, found.target_count > 0
    return {"required": required, "estimate": estimate, "estimate_job": job,
            "documents_in_review": reviews, "documents_processing": processing,
            "other_rebuild_running": other is not None, "other_rebuild_project_name": other_name}


# --- start -------------------------------------------------------------------------------------------------------

def start_embedding_change(session: Session, *, project: Project, to_model: AIModel, actor_user_id: UUID, consent: dict | None,
                           source: str, request_id: str | None, visible_project_ids: set[UUID] | None) -> ProjectEmbeddingRebuildRun | None:
    """Apply an Embedding change. Returns the rebuild run, or None when nothing has to be rebuilt.

    The caller has locked the project row and checked the permission; it commits.
    """
    require_no_open_rebuild(session, visible_project_ids=visible_project_ids)
    reviews, processing = blocking_documents(session, project.id)
    if reviews:
        raise AppError("embedding_rebuild_blocked_reviews", "Documents in review must finish or be withdrawn first", status_code=409,
                       details={"documents": reviews})
    if processing:
        raise AppError("embedding_rebuild_blocked_processing", "Documents still processing must finish first", status_code=409,
                       details={"documents": processing})
    previous = project.embedding_model_id
    if not rebuild_required(session, project.id, to_model.id):
        project.embedding_model_id = to_model.id
        discard_kept_vectors(session, project.id)  # RBKEEP610-001: nothing will reuse them
        return None
    if not isinstance(consent, dict) or consent.get("rebuild") is not True or consent.get("estimate_acknowledged") is not True:
        raise AppError("embedding_rebuild_consent_required", "Changing the Embedding model needs consent to rebuild vectors", status_code=422)
    estimate = _agreed_estimate(session, project, to_model, consent)
    if not estimate.target_count:
        project.embedding_model_id = to_model.id
        discard_kept_vectors(session, project.id)
        return None
    result = estimate.result or {}
    if result.get("incompatible_document_count") or result.get("incompatible_documents"):
        raise AppError("embedding_rebuild_chunks_incompatible", "Some documents must be reprocessed for this model", status_code=409,
                       details={"documents": result.get("incompatible_documents") or []})
    if current_digest(session, project.id, to_model.id) != estimate.target_digest:
        raise AppError("embedding_rebuild_estimate_stale", "The documents changed after the estimate; estimate again", status_code=409)
    discard_kept_vectors(session, project.id, keep_model_id=to_model.id)  # RBKEEP610-001: another model's vectors go
    from_model = previous or session.scalar(select(Target.old_model_id).where(Target.estimate_id == estimate.id,
                                                                              Target.old_model_id.is_not(None)).limit(1))
    now = datetime.now(UTC)
    run = ProjectEmbeddingRebuildRun(id=uuid4(), project_id=project.id, from_model_id=from_model, to_model_id=to_model.id,
        status="queued", requested_by=actor_user_id, request_source=source, total_versions=estimate.target_count, done_versions=0,
        estimate=result, queued_at=now, estimate_id=estimate.id, phase="building", filled_chunks=0, total_chunks=0,
        checkpoint={"previous_model_id": str(previous) if previous else None})
    session.add(run)
    project.embedding_model_id = to_model.id
    try:
        session.flush()
    except IntegrityError as exc:  # another request opened a run between the check and the insert
        raise AppError("embedding_rebuild_in_progress", "Another project's vectors are being rebuilt", status_code=409) from exc
    session.add(OutboxEvent(id=uuid4(), topic=TOPIC, aggregate_type="project_embedding_rebuild_run", aggregate_id=run.id,
        project_id=project.id, project_generation=project.work_generation,
        payload={"run_id": str(run.id), "project_id": str(project.id), "project_generation": project.work_generation},
        status="pending", attempts=0, available_at=now, created_at=now))
    # REEMB511-002 (CHG-511): what was estimated and agreed, recorded with the change.
    add_audit(session, actor_user_id=actor_user_id, action="project.embedding_rebuild.requested", resource_type="project",
              resource_id=project.id, result="success", request_id=request_id,
              summary={"rebuild_run_id": str(run.id), "source": source, "from_model_id": str(from_model) if from_model else None,
                       "to_model_id": str(to_model.id), "estimate": result, "estimate_id": str(estimate.id), "estimate_is_approximate": True,
                       "consent": {"rebuild": True, "estimate_acknowledged": True,
                                   "shown_estimate": consent.get("shown_estimate") if isinstance(consent.get("shown_estimate"), dict) else None}})
    return run


def _agreed_estimate(session: Session, project: Project, to_model: AIModel, consent: dict) -> Estimate:
    """RBEST610-002: the consent names a finished, unexpired estimate of this project and model."""
    raw = consent.get("estimate_id")
    if not raw:
        raise AppError("embedding_rebuild_estimate_required", "The consent must name the estimate that was shown", status_code=422)
    estimate_id = raw if isinstance(raw, UUID) else UUID(str(raw))  # the request schema has checked the form
    estimate = session.scalar(select(Estimate).where(Estimate.id == estimate_id).with_for_update())
    used = session.scalar(select(ProjectEmbeddingRebuildRun.id).where(ProjectEmbeddingRebuildRun.estimate_id == estimate_id).limit(1))
    if (estimate is None or estimate.project_id != project.id or estimate.to_model_id != to_model.id or used is not None
            or estimate.status != "ready" or not _fresh(estimate, datetime.now(UTC))):
        raise AppError("embedding_rebuild_estimate_not_ready", "The estimate is not finished or no longer valid", status_code=409)
    return estimate


def discard_kept_vectors(session: Session, project_id: UUID, *, keep_model_id: UUID | None = None) -> int:
    """RBKEEP610-001: kept vectors no rebuild will reuse are marked; recovery deletes them in the background."""
    statement = update(EmbeddingBuild).where(EmbeddingBuild.project_id == project_id, EmbeddingBuild.status == PENDING_BUILD)
    if keep_model_id is not None:
        statement = statement.where(EmbeddingBuild.embedding_profile_id.in_(
            select(EmbeddingProfile.id).where(EmbeddingProfile.model_id != keep_model_id)))
    return session.execute(statement.values(status=DISCARDED_BUILD).execution_options(synchronize_session=False)).rowcount or 0


# --- worker ------------------------------------------------------------------------------------------------------

def execute_embedding_rebuild(factory, *, run_id: UUID, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    with factory() as session:
        run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
        now = datetime.now(UTC)
        if run is None or run.status not in OPEN_STATUSES:
            return
        if run.status == "running" and run.lease_expires_at is not None and run.lease_expires_at > now:
            return
        if run.estimate_id is None:
            # D610-10: a run started before the upgrade keeps its new vectors for a retry but is not continued.
            _fail(session, run, "embedding_rebuild_upgrade_restart", settings)
            session.commit()
            return
        inflight = (run.checkpoint or {}).get("inflight")
        if inflight:
            target = session.get(Target, (run.estimate_id, UUID(inflight)))
            if target is None or target.state == "pending":
                # D511-06: a paid call may have been sent before the worker stopped; never send it again automatically.
                _fail(session, run, "embedding_rebuild_interrupted", settings)
                session.commit()
                return
        token = uuid4()
        run.status, run.lease_token, run.lease_expires_at = "running", token, now + LEASE
        run.started_at, run.heartbeat_at, run.attempt = run.started_at or now, now, run.attempt + 1
        phase = run.phase or "building"
        session.commit()
    try:
        if phase != "backfilling":
            for _round in range(MAX_SWITCH_ROUNDS):
                _build_pending(factory, run_id, token, settings)
                if _switch(factory, run_id, token, settings):
                    break
            else:
                raise AppError("embedding_rebuild_scope_changed", "Documents kept changing during the rebuild", status_code=409)
        _backfill(factory, run_id, token, settings)
        _succeed(factory, run_id, token)
    except Exception as exc:
        if isinstance(exc, AppError) and exc.code == "embedding_rebuild_lease_lost":
            return  # Another worker owns the run now.
        with factory() as session:
            run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
            if run is not None and run.status in OPEN_STATUSES:
                _fail(session, run, exc.code if isinstance(exc, AppError) else "embedding_rebuild_failed", settings)
                session.commit()
        return
    _cleanup_old(factory, run_id, settings)


def _claimed(session: Session, run_id: UUID, token: UUID) -> ProjectEmbeddingRebuildRun:
    run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
    if run is None or run.status != "running" or run.lease_token != token:
        raise AppError("embedding_rebuild_lease_lost", "The rebuild run was taken over", status_code=409)
    return run


def _renew(run: ProjectEmbeddingRebuildRun) -> None:
    now = datetime.now(UTC)
    run.heartbeat_at, run.lease_expires_at = now, now + LEASE


def _build_pending(factory, run_id: UUID, token: UUID, settings: Settings) -> None:
    """Build every pending target, one committed version at a time; vanished documents are skipped (RBREDO610-001)."""
    while True:
        with factory() as session:
            run = _claimed(session, run_id, token)
            ids = list(session.scalars(select(Target.version_id).where(Target.estimate_id == run.estimate_id, Target.state == "pending")
                                       .order_by(Target.version_id).limit(BUILD_PAGE)))
            session.commit()
        if not ids:
            return
        for version_id in ids:
            with factory() as session:
                _build_one(session, run_id, token, version_id, settings)


def _build_one(session: Session, run_id: UUID, token: UUID, version_id: UUID, settings: Settings) -> None:
    run = _claimed(session, run_id, token)
    target = session.get(Target, (run.estimate_id, version_id))
    if target is None or target.state != "pending":
        session.commit()
        return
    rows = _target_rows(session, run, target)
    if rows is not None and not _reuse_kept(session, target, rows, settings):
        run.checkpoint = {**(run.checkpoint or {}), "inflight": str(version_id)}
        session.commit()
        run = _claimed(session, run_id, token)
        target = session.get(Target, (run.estimate_id, version_id))
        rows = _target_rows(session, run, target)
        if rows is not None:
            build = _build_target(session, run, target, rows, settings)
            target.build_id, target.new_profile_id, target.new_index = build.id, build.embedding_profile_id, build.index_name
            target.state = "built"
            run = _claimed(session, run_id, token)
    if rows is None:
        target.state = "skipped"  # RBREDO610-001: the document left the scope; the others go on
    checkpoint = dict(run.checkpoint or {})
    checkpoint.pop("inflight", None)
    run.checkpoint = checkpoint
    run.done_versions = min(run.total_versions, run.done_versions + 1)
    _renew(run)
    session.commit()


def _target_rows(session: Session, run: ProjectEmbeddingRebuildRun, target: Target):
    """(project, document, version, chunks, model), or None when the document left the rebuild's scope."""
    project = session.get(Project, run.project_id)
    if project is None or project.status != "active":
        raise AppError("embedding_rebuild_scope_changed", "The project changed during the rebuild", status_code=409)
    model = session.get(AIModel, run.to_model_id)
    if model is None or not model.is_active or model.deleted_at is not None or model.model_type != "Embedding":
        raise AppError("embedding_model_required", "An active Embedding Model is required", status_code=409)
    version = session.get(DocumentVersion, target.version_id)
    document = session.get(Document, target.document_id)
    if version is None or document is None or document.is_deleted:
        return None
    if target.kind == "published":
        manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document.id))
        if version.status != "active" or manifest is None or manifest.document_version_id != version.id:
            return None
    elif version.status not in UNPUBLISHED_WITH_VECTORS:
        return None
    chunks = _active_chunks(session, version.id)
    if not chunks:
        raise AppError("embedding_chunks_required", "No chunks are available for embedding", status_code=409)
    return project, document, version, chunks, model


def _reuse_kept(session: Session, target: Target, rows, settings: Settings) -> bool:
    """RBKEEP610-001: a kept build from an earlier failed run is used when it still matches; otherwise it is discarded."""
    if target.reusable_build_id is None:
        return False
    _project, _document, _version, chunks, model = rows
    build = session.get(EmbeddingBuild, target.reusable_build_id)
    if build is None or build.status != PENDING_BUILD:
        return False
    contract = _contract(chunks, model, settings)
    if not _kept_matches(session, build, target, chunks, model, contract):
        build.status = DISCARDED_BUILD
        return False
    target.build_id, target.new_profile_id, target.new_index = build.id, build.embedding_profile_id, build.index_name
    target.chunk_count, target.state = len(chunks), "built"
    return True


def _new_chunk_values(chunk: Chunk, text_: str, model: AIModel, dimension: int, contract) -> dict[str, Any]:
    """The values a chunk takes once it is bound to the new model (also used by the backfill)."""
    from app.domain.embeddings import model_name
    strategy = dict(chunk.chunk_strategy or {})
    token_count = chunk.token_count
    if contract is not None and strategy.get("embedding_input_contract"):
        strategy["embedding_input_contract"] = contract.snapshot()
        strategy["tokenizer_version"] = contract.counter.version
        token_count = contract.counter.count(text_)
    content_hash = embedding_content_hash(retrieval_text=text_, embedding_model=str(model.id), embedding_model_version=model_name(model),
        embedding_dimension=dimension, normalizer_version=str(strategy["normalizer_version"]), tokenizer_version=str(strategy["tokenizer_version"]))
    return {"chunk_strategy": strategy, "token_count": token_count, "embedding_content_hash": content_hash, "embedding_model_id": model.id}


def _contract(chunks: list[Chunk], model: AIModel, settings: Settings):
    from app.domain.embedding_capacity import resolve_input_contract
    if not any((chunk.chunk_strategy or {}).get("embedding_input_contract") for chunk in chunks):
        return None
    contract = resolve_input_contract(model, settings)
    for chunk in chunks:
        if contract.counter.count((chunk.retrieval_text or "").strip()) > contract.limit:
            raise AppError("embedding_rebuild_chunks_incompatible", "A chunk is longer than the new model accepts", status_code=409)
    return contract


def _purge_build(session: Session, settings: Settings, build: EmbeddingBuild) -> None:
    """Delete a discarded build's index documents (unless the version uses that index) and its rows."""
    version = session.get(DocumentVersion, build.document_version_id)
    live = version is not None and (version.embedding_profile_id == build.embedding_profile_id
                                    or (version.extraction_artifact_uri or "") == f"opensearch://{build.index_name}")
    if build.index_name and not live:
        _delete_version_documents(settings, build.index_name, build.project_id, build.document_version_id)
    session.execute(update(Target).where(Target.reusable_build_id == build.id).values(reusable_build_id=None))
    session.execute(update(Target).where(Target.build_id == build.id).values(build_id=None))
    session.delete(build)


def _build_target(session: Session, run: ProjectEmbeddingRebuildRun, target: Target, rows, settings: Settings) -> EmbeddingBuild:
    """Embed one version with the new model and write it to a new index. Nothing the old version uses is changed."""
    from app.domain.embeddings import (EmbeddingRequest, _content_fingerprint, _profile_for_vectors, record_build_requests,
                                       request_embeddings, resolve_embedding_retrieval_text)
    project, document, version, chunks, model = rows
    # Discarded builds of this version leave before a new build writes the same index documents.
    for discarded in session.scalars(select(EmbeddingBuild).where(EmbeddingBuild.document_version_id == version.id,
                                                                  EmbeddingBuild.status == DISCARDED_BUILD).with_for_update()):
        _purge_build(session, settings, discarded)
    old_model = session.get(AIModel, version.embedding_model_id) if version.embedding_model_id else None
    old_profile = session.get(EmbeddingProfile, version.embedding_profile_id) if version.embedding_profile_id else None
    texts = [resolve_embedding_retrieval_text(chunk, model=old_model, profile=old_profile) for chunk in chunks]
    contract = _contract(chunks, model, settings)
    requests: list[EmbeddingRequest] = []
    scope = {"usage_purpose": "embedding_rebuild", "source_channel": "embedding_rebuild", "project_id": project.id,
             "document_id": document.id, "version_id": version.id}
    try:
        vectors, usage = request_embeddings(model, settings, texts, counter=contract.counter if contract else None, requests=requests)
    finally:
        # CHG-520 USE520-001 (D517-05): the provider has answered, so its usage is committed now; a later failure
        # (index write, scope change) must not roll it back.
        record_build_requests(session, model, requests, **scope, metadata={"rebuild_run_id": str(run.id)})
        session.commit()
    profile = _profile_for_vectors(session, model, version, vectors, chunks=chunks)
    values = [_new_chunk_values(chunk, text_, model, profile.vector_dimension, contract) for chunk, text_ in zip(chunks, texts, strict=True)]
    views = [_View(chunk, **value) for chunk, value in zip(chunks, values, strict=True)]
    fingerprint = _content_fingerprint(model, views, texts)
    _drop_conflicting_builds(session, version.id, profile.id, fingerprint)
    build = _persist_pending_build(session, model, profile, version, views, texts, vectors, fingerprint, usage)
    version_view = _View(version, embedding_model_id=model.id, embedding_profile_id=profile.id)
    for view, vector in zip(views, vectors, strict=True):
        checksum = vector_checksum(vector)
        object.__getattribute__(view, "_overrides")["embedding_vector_ref"] = (
            f"embedding://profiles/{profile.id}/versions/{version.id}/chunks/{view.id}#{checksum}")
    if target.kind == "published":
        from app.domain.review_publish import LiveOpenSearchPublishedAdapter, chunk_checksum
        result = LiveOpenSearchPublishedAdapter(settings).write_published_chunks(project_id=project.id, document=document,
            version=version_view, chunks=views, vectors=vectors, profile=profile)
        build.index_name, build.checksum = result.index_name, chunk_checksum(views)
    else:
        from app.domain.extraction_pipeline import LiveOpenSearchStagingIndexAdapter, staging_index_name
        index = f"{staging_index_name(settings.opensearch_index_prefix, project.id, version.id)}-edit-{uuid4().hex}"
        result = LiveOpenSearchStagingIndexAdapter(settings, index_override=index).write_chunks(project=project, document=document,
            version=version_view, chunks=views, vectors=vectors, profile=profile)
        build.index_name = result.index_name
    target.chunk_count = len(chunks)
    session.flush()
    return build


def _drop_conflicting_builds(session: Session, version_id: UUID, profile_id: UUID, fingerprint: str) -> None:
    """A version that used this model before may hold a build with the same key; it is not in use (D511-07)."""
    referenced = select(ActiveVersionManifest.embedding_build_id)
    session.execute(delete(EmbeddingBuild).where(EmbeddingBuild.document_version_id == version_id, EmbeddingBuild.embedding_profile_id == profile_id,
        EmbeddingBuild.content_fingerprint == fingerprint, EmbeddingBuild.id.not_in(referenced)))


def _persist_pending_build(session, model, profile, version, chunks, texts, vectors, fingerprint, usage) -> EmbeddingBuild:
    from app.domain.embeddings import _persist_embedding_build
    build = _persist_embedding_build(session, model, profile, version, chunks, texts, vectors, fingerprint, usage)
    build.status = PENDING_BUILD
    return build


_STILL_ELIGIBLE = """
(t.kind = 'published' AND EXISTS (
    SELECT 1 FROM active_version_manifests m JOIN documents d ON d.id = m.document_id
    JOIN document_versions v ON v.id = m.document_version_id
    WHERE m.document_id = t.document_id AND m.document_version_id = t.version_id AND d.is_deleted = false AND v.status = 'active'))
OR (t.kind = 'staging' AND EXISTS (
    SELECT 1 FROM document_versions v JOIN documents d ON d.id = v.document_id
    WHERE v.id = t.version_id AND d.is_deleted = false AND v.status IN ('submission_ready', 'review_rejected', 'review_cancelled')))
"""
_CHUNKS_CHANGED = """
NOT EXISTS (SELECT 1 FROM embedding_builds b WHERE b.id = t.build_id AND b.status = 'rebuild_pending')
OR (SELECT array_agg(x.chunk_id ORDER BY x.chunk_index) FROM embedding_build_vectors x WHERE x.embedding_build_id = t.build_id)
   IS DISTINCT FROM
   (SELECT array_agg(c.id ORDER BY c.chunk_index) FROM chunks c WHERE c.document_version_id = t.version_id AND c.status = 'active')
"""


def _switch(factory, run_id: UUID, token: UUID, settings: Settings) -> bool:
    """RBSWITCH610-001: every built version moves to its new build in one transaction, without reading chunk text.

    Returns False when some built versions no longer match their chunks; they go back to pending (RBREDO610-001).
    """
    with factory() as session:
        # The check reads the chunks of every built version, so it runs in its own transaction just before the switch;
        # the project is locked for writes, so nothing changes them in between (D610-16).
        run = _claimed(session, run_id, token)
        params = {"e": run.estimate_id, "model": run.to_model_id}
        skipped = session.execute(text("UPDATE project_embedding_rebuild_targets t SET state = 'skipped' "
                                       f"WHERE t.estimate_id = :e AND t.state = 'built' AND NOT ({_STILL_ELIGIBLE})"), params).rowcount or 0
        changed = session.execute(text("SELECT t.version_id, t.build_id FROM project_embedding_rebuild_targets t "
                                       f"WHERE t.estimate_id = :e AND t.state = 'built' AND ({_CHUNKS_CHANGED})"), params).all()
        if changed:
            for row in changed:
                target = session.get(Target, (run.estimate_id, row.version_id))
                target.state, target.build_id, target.new_profile_id, target.new_index = "pending", None, None, None
                if row.build_id is not None:
                    session.execute(update(EmbeddingBuild).where(EmbeddingBuild.id == row.build_id, EmbeddingBuild.status == PENDING_BUILD)
                                    .values(status=DISCARDED_BUILD))
            run.done_versions = max(0, run.done_versions - len(changed))
            _renew(run)
            session.commit()
            return False
        run.phase = "switching"
        run.checkpoint = {**(run.checkpoint or {}), "skipped_at_switch": skipped}
        _renew(run)
        session.commit()
    with factory() as session:
        run = _claimed(session, run_id, token)
        session.scalar(select(Project.id).where(Project.id == run.project_id).with_for_update())
        params = {"e": run.estimate_id, "model": run.to_model_id}
        snapshot = _contract_snapshot(session, run, settings)
        built = "FROM project_embedding_rebuild_targets t WHERE t.estimate_id = :e AND t.state = 'built'"
        session.execute(text("UPDATE project_embedding_rebuild_targets t SET old_index = b.index_name "
                             "FROM active_version_manifests m JOIN embedding_builds b ON b.id = m.embedding_build_id "
                             "WHERE t.estimate_id = :e AND t.state = 'built' AND t.kind = 'published' AND m.document_id = t.document_id"), params)
        session.execute(text("UPDATE project_embedding_rebuild_targets t "
                             "SET old_index = replace(coalesce(v.extraction_artifact_uri, ''), 'opensearch://', '') "
                             "FROM document_versions v WHERE t.estimate_id = :e AND t.state = 'built' AND t.kind = 'staging' AND v.id = t.version_id"), params)
        session.execute(text(f"UPDATE embedding_builds b SET status = 'superseded' {built} AND b.document_version_id = t.version_id "
                             "AND b.id <> t.build_id AND b.status IN ('completed', 'staged', 'published')"), params)
        session.execute(text("UPDATE embedding_builds b SET status = CASE WHEN t.kind = 'published' THEN 'published' ELSE 'staged' END "
                             f"{built} AND b.id = t.build_id"), params)
        session.execute(text("UPDATE active_version_manifests m SET embedding_profile_id = t.new_profile_id, embedding_build_id = t.build_id, "
                             f"lock_version = m.lock_version + 1 {built} AND t.kind = 'published' "
                             "AND m.document_id = t.document_id AND m.document_version_id = t.version_id"), params)
        session.execute(text("UPDATE document_versions v SET embedding_model_id = :model, embedding_profile_id = t.new_profile_id, "
                             "extraction_artifact_uri = CASE WHEN t.kind = 'staging' THEN 'opensearch://' || t.new_index "
                             f"ELSE v.extraction_artifact_uri END {built} AND v.id = t.version_id"), params)
        if snapshot is not None:
            session.execute(text("UPDATE document_versions v SET chunk_strategy = jsonb_set(v.chunk_strategy::jsonb, '{embedding_input_contract}', "
                                 f"CAST(:snapshot AS jsonb)) {built} AND v.id = t.version_id "
                                 "AND v.chunk_strategy::jsonb ? 'embedding_input_contract'"),
                            {**params, "snapshot": json.dumps(snapshot)})
        total = session.scalar(select(func.coalesce(func.sum(Target.chunk_count), 0)).where(Target.estimate_id == run.estimate_id,
                                                                                            Target.state == "built"))
        run.phase, run.filled_chunks, run.total_chunks = "backfilling", 0, int(total or 0)
        _renew(run)
        session.commit()
        return True


def _contract_snapshot(session: Session, run: ProjectEmbeddingRebuildRun, settings: Settings) -> dict | None:
    from app.domain.embedding_capacity import resolve_input_contract
    has_contract = session.scalar(text(
        "SELECT EXISTS (SELECT 1 FROM project_embedding_rebuild_targets t JOIN document_versions v ON v.id = t.version_id "
        "WHERE t.estimate_id = :e AND t.state = 'built' AND v.chunk_strategy::jsonb ? 'embedding_input_contract')"), {"e": run.estimate_id})
    if not has_contract:
        return None
    return resolve_input_contract(session.get(AIModel, run.to_model_id), settings).snapshot()


def _backfill(factory, run_id: UUID, token: UUID, settings: Settings) -> None:
    """RBFILL610-001: the chunk columns follow the new model in committed batches; a filled version is never redone."""
    from app.domain.embeddings import embedding_vector_ref, resolve_embedding_retrieval_text
    cache: dict[str, Any] = {}
    columns = load_only(Chunk.id, Chunk.document_version_id, Chunk.chunk_index, Chunk.retrieval_text, Chunk.chunk_strategy,
                        Chunk.token_count, Chunk.embedding_content_hash, Chunk.status)
    while True:
        with factory() as session:
            run = _claimed(session, run_id, token)
            candidates = list(session.scalars(select(Target).where(Target.estimate_id == run.estimate_id, Target.state == "built",
                                                                   Target.backfilled.is_(False)).order_by(Target.version_id).limit(200)))
            if not candidates:
                session.commit()
                return
            batch, size = [], 0
            for target in candidates:
                if batch and size + target.chunk_count > FILL_BATCH:
                    break
                batch.append(target)
                size += target.chunk_count
            model = session.get(AIModel, run.to_model_id)
            by_version = {target.version_id: target for target in batch}
            chunks = list(session.scalars(select(Chunk).options(columns).where(Chunk.document_version_id.in_(list(by_version)),
                                                                               Chunk.status == "active")))
            checksums = dict(session.execute(select(EmbeddingBuildVector.chunk_id, EmbeddingBuildVector.vector_checksum)
                                             .where(EmbeddingBuildVector.embedding_build_id.in_([t.build_id for t in batch]))).all())
            updates = []
            for chunk in chunks:
                target = by_version[chunk.document_version_id]
                old_model = _cached(session, cache, AIModel, target.old_model_id)
                old_profile = _cached(session, cache, EmbeddingProfile, target.old_profile_id)
                profile = _cached(session, cache, EmbeddingProfile, target.new_profile_id)
                text_ = resolve_embedding_retrieval_text(chunk, model=old_model, profile=old_profile)
                contract = _model_contract(model, settings, cache) if (chunk.chunk_strategy or {}).get("embedding_input_contract") else None
                values = _new_chunk_values(chunk, text_, model, profile.vector_dimension, contract)
                values["embedding_vector_ref"] = embedding_vector_ref(profile.id, chunk.document_version_id, chunk.id, checksums[chunk.id])
                updates.append({"id": chunk.id, **values})
            if updates:
                session.execute(update(Chunk), updates)
            for target in batch:
                target.backfilled = True
            run.filled_chunks = min(run.total_chunks, run.filled_chunks + len(updates)) if run.total_chunks else run.filled_chunks
            _renew(run)
            session.commit()


def _cached(session: Session, cache: dict[str, Any], model_class, key: UUID | None):
    if key is None:
        return None
    name = f"{model_class.__name__}:{key}"
    if name not in cache:
        cache[name] = session.get(model_class, key)
    return cache[name]


def _succeed(factory, run_id: UUID, token: UUID) -> None:
    with factory() as session:
        run = _claimed(session, run_id, token)
        built = session.scalar(select(func.count()).select_from(Target).where(Target.estimate_id == run.estimate_id, Target.state == "built"))
        skipped = session.scalar(select(func.count()).select_from(Target).where(Target.estimate_id == run.estimate_id, Target.state == "skipped"))
        now = datetime.now(UTC)
        run.status, run.completed_at, run.heartbeat_at = "succeeded", now, now
        run.lease_token, run.lease_expires_at = None, None
        run.done_versions = run.total_versions
        run.checkpoint = {**(run.checkpoint or {}), "cleanup_completed": False}
        discard_kept_vectors(session, run.project_id)  # RBKEEP610-001: unused leftovers after a success
        add_audit(session, actor_user_id=run.requested_by, action="project.embedding_rebuild.succeeded", resource_type="project",
                  resource_id=run.project_id, result="success", request_id=None,
                  summary={"rebuild_run_id": str(run.id), "to_model_id": str(run.to_model_id), "versions": int(built or 0),
                           "skipped_versions": int(skipped or 0), "chunks": run.total_chunks})
        session.commit()


def _fail(session: Session, run: ProjectEmbeddingRebuildRun, code: str, settings: Settings) -> None:
    """REEMB511-005 of CHG-511 with RBKEEP610-001: back to the previous model and the old vectors; new ones are kept."""
    project = session.scalar(select(Project).where(Project.id == run.project_id).with_for_update())
    previous = (run.checkpoint or {}).get("previous_model_id")
    if project is not None and project.embedding_model_id == run.to_model_id:
        project.embedding_model_id = UUID(previous) if previous else run.from_model_id
    now = datetime.now(UTC)
    run.status, run.completed_at, run.error_code = "failed", now, code[:100]
    run.lease_token, run.lease_expires_at = None, None
    kept = session.scalar(select(func.count()).select_from(EmbeddingBuild).where(EmbeddingBuild.project_id == run.project_id,
                                                                                 EmbeddingBuild.status == PENDING_BUILD))
    add_audit(session, actor_user_id=run.requested_by, action="project.embedding_rebuild.failed", resource_type="project",
              resource_id=run.project_id, result="failed", request_id=None,
              summary={"rebuild_run_id": str(run.id), "error_code": run.error_code, "done_versions": run.done_versions,
                       "total_versions": run.total_versions, "kept_versions": int(kept or 0),
                       "restored_model_id": str(project.embedding_model_id) if project else None})
    session.flush()


# --- cleanup and recovery ----------------------------------------------------------------------------------------

def _cleanup_old(factory, run_id: UUID, settings: Settings) -> None:
    """D511-07: delete the old vectors after the switch. A failure leaves unused data that recovery deletes later."""
    with factory() as session:
        run = session.get(ProjectEmbeddingRebuildRun, run_id)
        if run is None or run.estimate_id is None:
            return
        estimate_id, project_id = run.estimate_id, run.project_id
    failed = 0
    after: UUID | None = None
    while True:
        with factory() as session:
            query = select(Target).where(Target.estimate_id == estimate_id, Target.state == "built", Target.cleaned.is_(False))
            if after is not None:
                query = query.where(Target.version_id > after)
            rows = list(session.scalars(query.order_by(Target.version_id).limit(200)))
            if not rows:
                session.commit()
                break
            for target in rows:
                after = target.version_id
                try:
                    if target.kind == "published":
                        if target.old_index:
                            _delete_version_documents(settings, target.old_index, project_id, target.version_id)
                    elif target.old_index and target.old_index != target.new_index:
                        _delete_staging_index(settings, target.old_index, project_id, target.version_id)
                except AppError:
                    failed += 1
                    continue
                session.execute(delete(EmbeddingBuildVector).where(EmbeddingBuildVector.embedding_build_id.in_(
                    select(EmbeddingBuild.id).where(EmbeddingBuild.document_version_id == target.version_id,
                                                    EmbeddingBuild.status == "superseded"))))
                target.cleaned = True
            session.commit()
    with factory() as session:
        run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
        if run is not None:
            run.checkpoint = {**(run.checkpoint or {}), "cleanup_completed": not failed}
            session.commit()


def _cleanup_legacy(factory, run_id: UUID, cleanup: list[dict[str, str]], settings: Settings) -> None:
    """Runs from before CHG-610 kept their cleanup list in the checkpoint (D610-11)."""
    remaining = []
    for row in cleanup:
        try:
            if row["kind"] == "published":
                _delete_version_documents(settings, row["old_index"], UUID(row["project_id"]), UUID(row["version_id"]))
            elif row["old_index"] and row["old_index"] != row["new_index"]:
                _delete_staging_index(settings, row["old_index"], UUID(row["project_id"]), UUID(row["version_id"]))
            with factory() as session:
                ids = [UUID(value) for value in row.get("old_build_ids", "").split(",") if value]
                if ids:
                    session.execute(delete(EmbeddingBuildVector).where(EmbeddingBuildVector.embedding_build_id.in_(ids)))
                session.commit()
        except AppError:
            remaining.append(row)
    with factory() as session:
        run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
        if run is not None:
            run.checkpoint = {**(run.checkpoint or {}), "cleanup": remaining, "cleanup_completed": not remaining}
            session.commit()


def _delete_version_documents(settings: Settings, index: str, project_id: UUID, version_id: UUID) -> None:
    """Delete one version's documents; published indexes are shared by projects, so never the whole index."""
    from app.domain import index_layout
    physical = index_layout.split_ref(index)[0] if index else ""
    if not physical or not re.fullmatch(re.escape(settings.opensearch_index_prefix.lower()) + r"-(published|staging)-[a-z0-9_.-]+", physical):
        return
    from app.domain.extraction_pipeline import LiveOpenSearchStagingIndexAdapter
    adapter = LiveOpenSearchStagingIndexAdapter(settings, index_override=index)
    # CHG-604: a shared staging reference narrows the deletion to its target.
    query = {"query": {"bool": {"filter": index_layout.target_filters(index) + [
        {"term": {"project_id": str(project_id)}}, {"term": {"document_version_id": str(version_id)}}]}}}
    adapter.request("POST", settings.opensearch_url.rstrip("/") + f"/{physical}/_delete_by_query?conflicts=proceed&refresh=true",
                    json.dumps(query).encode(), allow_missing=True, read_json=True)


def _delete_staging_index(settings: Settings, index: str, project_id: UUID, version_id: UUID) -> None:
    from app.domain.extraction_pipeline import LiveOpenSearchStagingIndexAdapter, staging_index_name
    from app.domain import index_layout
    base = staging_index_name(settings.opensearch_index_prefix, project_id, version_id)
    if not index_layout.ref_belongs_to(index, base):
        return  # Only this version's own staging index (or shared target, CHG-604) may be deleted.
    LiveOpenSearchStagingIndexAdapter(settings, index_override=index).delete_version(project_id=project_id, version_id=version_id)


CLEANUP_RETRY_AFTER = timedelta(minutes=10)
REQUEUE_AFTER = timedelta(minutes=10)


def recover_embedding_rebuilds(session: Session, settings: Settings | None = None) -> int:
    """Queue a run or estimate whose worker stopped; settle queued ones that can no longer start (CHG-520 ARCH520-001)."""
    settings = settings or get_settings()
    now = datetime.now(UTC)
    stale = list(session.scalars(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.status == "running",
        ProjectEmbeddingRebuildRun.lease_expires_at < now).with_for_update(skip_locked=True).limit(5)))
    for run in stale:
        run.status, run.lease_token, run.lease_expires_at = "queued", None, None
        project = session.get(Project, run.project_id)
        _queue_event(session, TOPIC, "project_embedding_rebuild_run", run.id, run.project_id, project, now)
    settled = 0
    query = select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.status == "queued")
    if stale:
        query = query.where(ProjectEmbeddingRebuildRun.id.not_in([run.id for run in stale]))
    queued = list(session.scalars(query.order_by(ProjectEmbeddingRebuildRun.queued_at).with_for_update(skip_locked=True).limit(5)))
    for run in queued:
        project = session.get(Project, run.project_id)
        if project is None or project.status != "active":
            # Its event is cancelled for an archived project; without this the run would lock every Embedding change.
            _fail(session, run, "project_archived", settings)
            settled += 1
        elif not _has_live_event(session, TOPIC, run.id, now):
            _queue_event(session, TOPIC, "project_embedding_rebuild_run", run.id, run.project_id, project, now)
            settled += 1
    return len(stale) + settled + _recover_estimates(session, now)


def _recover_estimates(session: Session, now: datetime) -> int:
    count = 0
    for estimate in session.scalars(select(Estimate).where(Estimate.status.in_(OPEN_STATUSES)).order_by(Estimate.created_at)
                                    .with_for_update(skip_locked=True).limit(10)):
        project = session.get(Project, estimate.project_id)
        if project is None or project.status != "active":
            estimate.status, estimate.completed_at, estimate.error_code = "failed", now, "project_archived"
            estimate.lease_token = estimate.lease_expires_at = None
            count += 1
        elif estimate.status == "running" and estimate.lease_expires_at is not None and estimate.lease_expires_at < now:
            estimate.status, estimate.lease_token, estimate.lease_expires_at = "queued", None, None
            _queue_event(session, ESTIMATE_TOPIC, "project_embedding_rebuild_estimate", estimate.id, estimate.project_id, project, now)
            count += 1
        elif estimate.status == "queued" and not _has_live_event(session, ESTIMATE_TOPIC, estimate.id, now):
            _queue_event(session, ESTIMATE_TOPIC, "project_embedding_rebuild_estimate", estimate.id, estimate.project_id, project, now)
            count += 1
    return count


def _queue_event(session: Session, topic: str, aggregate_type: str, aggregate_id: UUID, project_id: UUID, project: Project | None,
                 now: datetime) -> None:
    key = "run_id" if topic == TOPIC else "estimate_id"
    session.add(OutboxEvent(id=uuid4(), topic=topic, aggregate_type=aggregate_type, aggregate_id=aggregate_id,
        project_id=project_id, project_generation=project.work_generation if project else None,
        payload={key: str(aggregate_id), "project_id": str(project_id)}, status="pending", attempts=0,
        available_at=now, created_at=now))


def _has_live_event(session: Session, topic: str, aggregate_id: UUID, now: datetime) -> bool:
    """An event still waits for dispatch, or was dispatched recently enough that its task may still start."""
    return session.scalar(select(OutboxEvent.id).where(OutboxEvent.topic == topic, OutboxEvent.aggregate_id == aggregate_id,
        (OutboxEvent.status.in_(("pending", "dispatching")))
        | ((OutboxEvent.status == "dispatched") & (OutboxEvent.processed_at > now - REQUEUE_AFTER))).limit(1)) is not None


def retry_rebuild_cleanup(factory, settings: Settings | None = None, *, limit: int = 5) -> int:
    """CHG-520 REEMB520-002 (D511-07): retry deleting old vectors after a switch; delete discarded kept vectors."""
    settings = settings or get_settings()
    before = datetime.now(UTC) - CLEANUP_RETRY_AFTER
    run = ProjectEmbeddingRebuildRun
    with factory() as session:
        legacy = session.execute(select(run.id, run.status, run.checkpoint).where(
            run.completed_at < before, run.estimate_id.is_(None),
            ((run.status == "succeeded") & (func.jsonb_array_length(func.coalesce(run.checkpoint["cleanup"], text("'[]'::jsonb"))) > 0))
            | ((run.status == "failed") & (func.jsonb_array_length(func.coalesce(run.checkpoint["discard"], text("'[]'::jsonb"))) > 0)))
            .order_by(run.completed_at).limit(limit)).all()
        current = list(session.scalars(select(run.id).where(run.completed_at < before, run.status == "succeeded", run.estimate_id.is_not(None),
            run.checkpoint["cleanup_completed"].astext == "false").order_by(run.completed_at).limit(limit)))
    for run_id, status, checkpoint in legacy:
        if status == "succeeded":
            _cleanup_legacy(factory, run_id, list((checkpoint or {}).get("cleanup") or []), settings)
        else:
            _discard_legacy(factory, run_id, list((checkpoint or {}).get("discard") or []), settings)
    for run_id in current:
        _cleanup_old(factory, run_id, settings)
    purged = purge_discarded_vectors(factory, settings)
    _prune_targets(factory)
    return len(legacy) + len(current) + purged


def purge_discarded_vectors(factory, settings: Settings | None = None, *, limit: int = 100) -> int:
    """RBKEEP610-001: discarded kept builds leave (index documents, then rows); never while their project rebuilds."""
    settings = settings or get_settings()
    purged = 0
    with factory() as session:
        rebuilding = rebuild_running_projects(session)
        builds = list(session.scalars(select(EmbeddingBuild).where(EmbeddingBuild.status == DISCARDED_BUILD)
                                      .order_by(EmbeddingBuild.created_at).with_for_update(skip_locked=True).limit(limit)))
        for build in builds:
            if build.project_id in rebuilding:
                continue
            try:
                _purge_build(session, settings, build)
            except AppError:
                continue  # Retried on the next pass.
            purged += 1
        session.commit()
    return purged


def _prune_targets(factory, *, batches: int = 20) -> None:
    """Target rows of estimates nobody will use again leave in batches (estimates older than a day)."""
    cutoff = datetime.now(UTC) - TARGET_RETENTION
    with factory() as session:
        estimate_id = session.scalar(text(
            "SELECT e.id FROM project_embedding_rebuild_estimates e WHERE e.created_at < :cutoff AND e.status IN ('ready', 'failed') "
            "AND EXISTS (SELECT 1 FROM project_embedding_rebuild_targets t WHERE t.estimate_id = e.id) "
            "AND NOT EXISTS (SELECT 1 FROM project_embedding_rebuild_runs r WHERE r.estimate_id = e.id AND (r.status IN ('queued', 'running') "
            "OR (r.status = 'succeeded' AND coalesce(r.checkpoint->>'cleanup_completed', 'true') <> 'true'))) "
            "ORDER BY e.created_at LIMIT 1"), {"cutoff": cutoff})
    if estimate_id is None:
        return
    for _ in range(batches):
        with factory() as session:
            deleted = session.execute(text(
                "DELETE FROM project_embedding_rebuild_targets WHERE (estimate_id, version_id) IN "
                "(SELECT estimate_id, version_id FROM project_embedding_rebuild_targets WHERE estimate_id = :e LIMIT :n)"),
                {"e": estimate_id, "n": FILL_BATCH}).rowcount
            session.commit()
        if not deleted:
            return


def _discard_legacy(factory, run_id: UUID, rows: list[dict[str, str]], settings: Settings) -> None:
    remaining = []
    for row in rows:
        try:
            _delete_version_documents(settings, row["index"], UUID(row["project_id"]), UUID(row["version_id"]))
        except AppError:
            remaining.append(row)
    with factory() as session:
        run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
        if run is not None:
            run.checkpoint = {**(run.checkpoint or {}), "discard": remaining}
            session.commit()


def rebuild_running_projects(session: Session) -> set[UUID]:
    return set(session.scalars(select(ProjectEmbeddingRebuildRun.project_id).where(ProjectEmbeddingRebuildRun.status.in_(OPEN_STATUSES))))
