"""CHG-511 B-084: rebuild a project's vectors with a new Embedding model.

Order (D511-01, D511-07): check -> lock the project -> build new vectors beside the old ones -> switch every
version in one transaction -> delete the old vectors. A failure before the switch drops the new vectors and puts
the project back on its previous Embedding model (REEMB511-005). The project is locked while a run is open
(REEMB511-004) and only one run may be open in the whole system (REEMB511-010).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import (ActiveVersionManifest, AIModel, Chunk, Document, DocumentContentUpdate, DocumentVersion,
                           EmbeddingBuild, EmbeddingBuildVector, EmbeddingProfile, OutboxEvent, PipelineRun, Project,
                           ProjectEmbeddingRebuildRun, User)
from app.domain.retrieval_text import embedding_content_hash
from app.domain.vector_checksum import vector_checksum
from app.services.audit import add_audit

TOPIC = "project.embedding_rebuild.requested"
OPEN_STATUSES = ("queued", "running")
LEASE = timedelta(minutes=30)
# REEMB511-009: versions in review or being published (Q511-5 A) and versions still being processed block a change.
REVIEW_STATUSES = {"pending_manager_review", "pending_owner_review", "approved", "publishing", "production_indexing", "graph_syncing"}
PROCESSING_STATUSES = {"queued", "processing", "ready_for_extraction"}
# D511-12: the unpublished versions that already have vectors and a staging index.
UNPUBLISHED_WITH_VECTORS = {"submission_ready", "review_rejected", "review_cancelled"}
LIVE_BUILD_STATUSES = ("completed", "staged", "published")
PENDING_BUILD = "rebuild_pending"


@dataclass(frozen=True)
class RebuildTarget:
    version_id: UUID
    document_id: UUID
    kind: str  # published | staging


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
    """REEMB511-004: every write and every search of a project waits for its rebuild."""
    if open_run(session, project_id=project_id) is not None:
        raise AppError("project_embedding_rebuild_running", "This project's vectors are being rebuilt; try again when it finishes",
                       status_code=409, details={"project_id": str(project_id)})


def guard_request(session: Session, project_id: UUID) -> None:
    """REEMB511-004: inside an HTTP request, anything but a read waits for the project's rebuild."""
    from app.core.middleware import READ_METHODS, REQUEST_METHOD
    method = REQUEST_METHOD.get()
    if method is not None and method not in READ_METHODS:
        require_project_not_rebuilding(session, project_id)


def require_no_open_rebuild(session: Session, *, visible_project_ids: set[UUID] | None) -> None:
    """REEMB511-010: a new Embedding change waits for any open rebuild in the system."""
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
                          .order_by(desc(ProjectEmbeddingRebuildRun.queued_at), desc(ProjectEmbeddingRebuildRun.id)).limit(1))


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
    }


# --- scope, estimate and preconditions --------------------------------------------------------------------------

def rebuild_targets(session: Session, project_id: UUID, to_model_id: UUID) -> list[RebuildTarget]:
    """REEMB511-009 / D511-04 / D511-12: each document's published version and its newest unpublished version
    that already has vectors, when they were built with another model. Older history versions are left alone."""
    from app.domain.staging_retention import retention_state
    targets: list[RebuildTarget] = []
    rows = session.execute(select(ActiveVersionManifest.document_id, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.id == ActiveVersionManifest.document_version_id)
        .join(Document, Document.id == ActiveVersionManifest.document_id)
        .where(ActiveVersionManifest.project_id == project_id, Document.is_deleted.is_(False),
               DocumentVersion.status == "active")).all()
    published = {document_id for document_id, _version in rows}
    for document_id, version in rows:
        if version.embedding_model_id != to_model_id and version.embedding_profile_id is not None:
            targets.append(RebuildTarget(version.id, document_id, "published"))
    documents = session.scalars(select(Document.id).where(Document.project_id == project_id, Document.is_deleted.is_(False))).all()
    for document_id in documents:
        newest = session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == document_id,
            DocumentVersion.status.not_in(("active", "inactive")))
            .order_by(desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision), desc(DocumentVersion.created_at)).limit(1))
        if (newest is None or newest.status not in UNPUBLISHED_WITH_VECTORS or newest.embedding_profile_id is None
                or newest.embedding_model_id == to_model_id):
            continue
        if document_id in published and newest.created_at is not None:
            active = next(version for doc, version in rows if doc == document_id)
            if active.created_at is not None and newest.created_at < active.created_at:
                continue
        state = retention_state(session, newest.id)
        if state and state["expired"]:
            continue
        if session.scalar(select(EmbeddingBuild.id).where(EmbeddingBuild.document_version_id == newest.id,
                EmbeddingBuild.embedding_profile_id == newest.embedding_profile_id,
                EmbeddingBuild.status.in_(LIVE_BUILD_STATUSES)).limit(1)) is None:
            continue
        targets.append(RebuildTarget(newest.id, document_id, "staging"))
    return targets


def blocking_documents(session: Session, project_id: UUID) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """REEMB511-009: (documents in review, documents still processing)."""
    def rows(where) -> list[dict[str, object]]:
        found = session.execute(select(Document.id, Document.title).join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(Document.project_id == project_id, Document.is_deleted.is_(False), where).distinct()).all()
        return [{"document_id": str(row.id), "title": row.title} for row in found]
    reviews = rows(DocumentVersion.status.in_(REVIEW_STATUSES))
    processing = rows(DocumentVersion.status.in_(PROCESSING_STATUSES)
        | DocumentVersion.id.in_(select(PipelineRun.document_version_id).where(PipelineRun.status.in_(("queued", "running", "processing"))))
        | DocumentVersion.id.in_(select(DocumentContentUpdate.document_version_id).where(DocumentContentUpdate.status.in_(("queued", "running", "cancelling")))))
    return reviews, processing


def rebuild_estimate(session: Session, project_id: UUID, to_model: AIModel, settings: Settings | None = None) -> dict[str, object]:
    """REEMB511-002: documents, chunks and estimated tokens (a local count, not the provider's bill)."""
    from app.domain.embeddings import estimated_tokens
    targets = rebuild_targets(session, project_id, to_model.id)
    chunk_rows = session.execute(select(Chunk.document_version_id, Chunk.retrieval_text).where(
        Chunk.document_version_id.in_([target.version_id for target in targets]), Chunk.status == "active")).all() if targets else []
    tokens = sum(estimated_tokens(row.retrieval_text or "") for row in chunk_rows)
    return {"document_count": len({target.document_id for target in targets}), "version_count": len(targets),
            "chunk_count": len(chunk_rows), "estimated_tokens": tokens, "estimate_method": "local_token_count",
            "incompatible_documents": _incompatible_documents(session, targets, to_model, settings or get_settings())}


def _incompatible_documents(session: Session, targets: list[RebuildTarget], to_model: AIModel, settings: Settings) -> list[dict[str, object]]:
    """D511-13: a chunk longer than the new model accepts needs reprocessing, not a rebuild."""
    from app.domain.embedding_capacity import resolve_input_contract
    found: list[dict[str, object]] = []
    contract = None
    for target in targets:
        chunks = list(session.scalars(select(Chunk).where(Chunk.document_version_id == target.version_id, Chunk.status == "active")))
        if not any((chunk.chunk_strategy or {}).get("embedding_input_contract") for chunk in chunks):
            continue  # Historical v2 chunks have no input contract to check.
        try:
            contract = contract or resolve_input_contract(to_model, settings)
        except AppError:
            found.append({"document_id": str(target.document_id), "reason": "model_capacity_unavailable"})
            continue
        if any(contract.counter.count((chunk.retrieval_text or "").strip()) > contract.limit for chunk in chunks):
            found.append({"document_id": str(target.document_id), "reason": "chunk_too_large"})
    if found:
        titles = dict(session.execute(select(Document.id, Document.title).where(Document.id.in_([UUID(row["document_id"]) for row in found]))).all())
        for row in found:
            row["title"] = titles.get(UUID(row["document_id"]))
    return found


def rebuild_plan(session: Session, project: Project, to_model: AIModel, *, visible_project_ids: set[UUID] | None) -> dict[str, object]:
    """What the confirmation dialog shows for an Embedding change of one project."""
    reviews, processing = blocking_documents(session, project.id)
    estimate = rebuild_estimate(session, project.id, to_model)
    other = open_run(session)
    other_name = None
    if other is not None and (visible_project_ids is None or other.project_id in visible_project_ids):
        other_project = session.get(Project, other.project_id)
        other_name = other_project.name if other_project else None
    return {"required": estimate["version_count"] > 0, "estimate": estimate,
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
    estimate = rebuild_estimate(session, project.id, to_model)
    previous = project.embedding_model_id
    if not estimate["version_count"]:
        project.embedding_model_id = to_model.id
        return None
    if estimate["incompatible_documents"]:
        raise AppError("embedding_rebuild_chunks_incompatible", "Some documents must be reprocessed for this model", status_code=409,
                       details={"documents": estimate["incompatible_documents"]})
    if not isinstance(consent, dict) or consent.get("rebuild") is not True or consent.get("estimate_acknowledged") is not True:
        raise AppError("embedding_rebuild_consent_required", "Changing the Embedding model needs consent to rebuild vectors", status_code=422,
                       details={"estimate": estimate})
    targets = rebuild_targets(session, project.id, to_model.id)
    from_model = previous or session.get(DocumentVersion, targets[0].version_id).embedding_model_id
    now = datetime.now(UTC)
    run = ProjectEmbeddingRebuildRun(id=uuid4(), project_id=project.id, from_model_id=from_model, to_model_id=to_model.id,
        status="queued", requested_by=actor_user_id, request_source=source, total_versions=len(targets), done_versions=0,
        estimate=estimate, queued_at=now,
        checkpoint={"previous_model_id": str(previous) if previous else None,
                    "targets": [{"version_id": str(t.version_id), "document_id": str(t.document_id), "kind": t.kind} for t in targets],
                    "built": {}})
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
    # REEMB511-002: what was estimated and agreed, recorded with the change.
    add_audit(session, actor_user_id=actor_user_id, action="project.embedding_rebuild.requested", resource_type="project",
              resource_id=project.id, result="success", request_id=request_id,
              summary={"rebuild_run_id": str(run.id), "source": source, "from_model_id": str(from_model) if from_model else None,
                       "to_model_id": str(to_model.id), "estimate": estimate, "estimate_is_approximate": True,
                       "consent": {"rebuild": True, "estimate_acknowledged": True,
                                   "shown_estimate": consent.get("shown_estimate") if isinstance(consent.get("shown_estimate"), dict) else None}})
    return run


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
        inflight = (run.checkpoint or {}).get("inflight")
        if inflight and inflight not in (run.checkpoint or {}).get("built", {}):
            # D511-06: a paid call may have been sent before the worker stopped; never send it again automatically.
            _fail(session, run, "embedding_rebuild_interrupted", settings)
            session.commit()
            return
        token = uuid4()
        run.status, run.lease_token, run.lease_expires_at = "running", token, now + LEASE
        run.started_at, run.heartbeat_at, run.attempt = run.started_at or now, now, run.attempt + 1
        session.commit()
    try:
        with factory() as session:
            run = session.get(ProjectEmbeddingRebuildRun, run_id)
            targets = list((run.checkpoint or {}).get("targets", []))
        for target in targets:
            with factory() as session:
                run = _claimed(session, run_id, token)
                if target["version_id"] in (run.checkpoint or {}).get("built", {}):
                    continue
                run.checkpoint = {**run.checkpoint, "inflight": target["version_id"]}
                session.commit()
                built = _build_target(session, run, target, settings)
                run = _claimed(session, run_id, token)
                checkpoint = dict(run.checkpoint)
                checkpoint["built"] = {**checkpoint.get("built", {}), target["version_id"]: built}
                checkpoint.pop("inflight", None)
                run.checkpoint, run.done_versions = checkpoint, len(checkpoint["built"])
                run.heartbeat_at, run.lease_expires_at = datetime.now(UTC), datetime.now(UTC) + LEASE
                session.commit()
        with factory() as session:
            run = _claimed(session, run_id, token)
            cleanup = _switch(session, run, settings)
            session.commit()
    except Exception as exc:
        if isinstance(exc, AppError) and exc.code == "embedding_rebuild_lease_lost":
            return  # Another worker owns the run now.
        with factory() as session:
            run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
            if run is not None and run.status in OPEN_STATUSES:
                _fail(session, run, exc.code if isinstance(exc, AppError) else "embedding_rebuild_failed", settings)
                session.commit()
        return
    _cleanup_old(factory, run_id, cleanup, settings)


def _claimed(session: Session, run_id: UUID, token: UUID) -> ProjectEmbeddingRebuildRun:
    run = session.scalar(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.id == run_id).with_for_update())
    if run is None or run.status != "running" or run.lease_token != token:
        raise AppError("embedding_rebuild_lease_lost", "The rebuild run was taken over", status_code=409)
    return run


def _target_rows(session: Session, run: ProjectEmbeddingRebuildRun, target: dict) -> tuple[Project, Document, DocumentVersion, list[Chunk], AIModel]:
    project = session.get(Project, run.project_id)
    version = session.get(DocumentVersion, UUID(target["version_id"]))
    document = session.get(Document, UUID(target["document_id"]))
    model = session.get(AIModel, run.to_model_id)
    if project is None or project.status != "active" or version is None or document is None or document.is_deleted:
        raise AppError("embedding_rebuild_scope_changed", "The project or document changed during the rebuild", status_code=409)
    if model is None or not model.is_active or model.deleted_at is not None or model.model_type != "Embedding":
        raise AppError("embedding_model_required", "An active Embedding Model is required", status_code=409)
    expected = "active" if target["kind"] == "published" else None
    if (expected and version.status != expected) or (not expected and version.status not in UNPUBLISHED_WITH_VECTORS):
        raise AppError("embedding_rebuild_scope_changed", "The document changed during the rebuild", status_code=409)
    chunks = list(session.scalars(select(Chunk).where(Chunk.document_version_id == version.id, Chunk.status == "active").order_by(Chunk.chunk_index)))
    if not chunks:
        raise AppError("embedding_chunks_required", "No chunks are available for embedding", status_code=409)
    return project, document, version, chunks, model


def _new_chunk_values(chunk: Chunk, text: str, model: AIModel, dimension: int, contract) -> dict[str, Any]:
    """The values a chunk takes once it is bound to the new model (also used at the switch)."""
    from app.domain.embeddings import model_name
    strategy = dict(chunk.chunk_strategy or {})
    token_count = chunk.token_count
    if contract is not None and strategy.get("embedding_input_contract"):
        strategy["embedding_input_contract"] = contract.snapshot()
        strategy["tokenizer_version"] = contract.counter.version
        token_count = contract.counter.count(text)
    content_hash = embedding_content_hash(retrieval_text=text, embedding_model=str(model.id), embedding_model_version=model_name(model),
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


def _build_target(session: Session, run: ProjectEmbeddingRebuildRun, target: dict, settings: Settings) -> dict[str, str]:
    """Embed one version with the new model and write it to a new index. Nothing the old version uses is changed."""
    from app.domain.embeddings import (EmbeddingRequest, _content_fingerprint, _profile_for_vectors, record_build_requests,
                                       request_embeddings, resolve_embedding_retrieval_text)
    project, document, version, chunks, model = _target_rows(session, run, target)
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
    values = [_new_chunk_values(chunk, text, model, profile.vector_dimension, contract) for chunk, text in zip(chunks, texts, strict=True)]
    views = [_View(chunk, **value) for chunk, value in zip(chunks, values, strict=True)]
    fingerprint = _content_fingerprint(model, views, texts)
    _drop_conflicting_builds(session, version.id, profile.id, fingerprint)
    build = _persist_pending_build(session, model, profile, version, views, texts, vectors, fingerprint, usage)
    version_view = _View(version, embedding_model_id=model.id, embedding_profile_id=profile.id)
    for view, vector in zip(views, vectors, strict=True):
        checksum = vector_checksum(vector)
        object.__getattribute__(view, "_overrides")["embedding_vector_ref"] = (
            f"embedding://profiles/{profile.id}/versions/{version.id}/chunks/{view.id}#{checksum}")
    if target["kind"] == "published":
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
    session.flush()
    return {"build_id": str(build.id), "profile_id": str(profile.id), "index": build.index_name or ""}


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


def _switch(session: Session, run: ProjectEmbeddingRebuildRun, settings: Settings) -> list[dict[str, str]]:
    """D511-01: every version moves to its new build in this one transaction, or none does."""
    from app.domain.embeddings import embedding_vector_ref, resolve_embedding_retrieval_text
    project = session.scalar(select(Project).where(Project.id == run.project_id).with_for_update())
    built = (run.checkpoint or {}).get("built", {})
    cleanup: list[dict[str, str]] = []
    model = session.get(AIModel, run.to_model_id)
    for target in (run.checkpoint or {}).get("targets", []):
        record = built[target["version_id"]]
        _project, document, version, chunks, _model = _target_rows(session, run, target)
        build = session.get(EmbeddingBuild, UUID(record["build_id"]))
        profile = session.get(EmbeddingProfile, UUID(record["profile_id"]))
        rows = list(session.scalars(select(EmbeddingBuildVector).where(EmbeddingBuildVector.embedding_build_id == build.id)
                                    .order_by(EmbeddingBuildVector.chunk_index)))
        if build is None or build.status != PENDING_BUILD or [row.chunk_id for row in rows] != [chunk.id for chunk in chunks]:
            raise AppError("embedding_rebuild_scope_changed", "The document changed during the rebuild", status_code=409)
        old_model = session.get(AIModel, version.embedding_model_id) if version.embedding_model_id else None
        old_profile = session.get(EmbeddingProfile, version.embedding_profile_id) if version.embedding_profile_id else None
        texts = [resolve_embedding_retrieval_text(chunk, model=old_model, profile=old_profile) for chunk in chunks]
        contract = _contract(chunks, model, settings)
        old = {"version_id": str(version.id), "document_id": str(document.id), "project_id": str(project.id), "kind": target["kind"],
               "old_profile_id": str(version.embedding_profile_id), "old_index": "", "new_index": record["index"]}
        for chunk, text, row in zip(chunks, texts, rows, strict=True):
            for name, value in _new_chunk_values(chunk, text, model, profile.vector_dimension, contract).items():
                setattr(chunk, name, value)
            chunk.embedding_vector_ref = embedding_vector_ref(profile.id, version.id, chunk.id, row.vector_checksum)
        if contract is not None and (version.chunk_strategy or {}).get("embedding_input_contract"):
            version.chunk_strategy = {**(version.chunk_strategy or {}), "embedding_input_contract": contract.snapshot()}
        superseded = select(EmbeddingBuild).where(EmbeddingBuild.document_version_id == version.id, EmbeddingBuild.id != build.id,
                                                  EmbeddingBuild.status.in_(LIVE_BUILD_STATUSES))
        old_builds = list(session.scalars(superseded))
        if target["kind"] == "published":
            manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document.id).with_for_update())
            if manifest is None or manifest.document_version_id != version.id:
                raise AppError("embedding_rebuild_scope_changed", "The published version changed during the rebuild", status_code=409)
            old["old_index"] = next((b.index_name for b in old_builds if b.id == manifest.embedding_build_id and b.index_name), "")
            manifest.embedding_profile_id, manifest.embedding_build_id = profile.id, build.id
            manifest.lock_version += 1
            build.status = "published"
        else:
            old["old_index"] = (version.extraction_artifact_uri or "").removeprefix("opensearch://")
            version.extraction_artifact_uri = f"opensearch://{record['index']}"
            build.status = "staged"
        for old_build in old_builds:
            old_build.status = "superseded"
        old["old_build_ids"] = ",".join(str(b.id) for b in old_builds)
        version.embedding_model_id, version.embedding_profile_id = model.id, profile.id
        cleanup.append(old)
    now = datetime.now(UTC)
    run.status, run.completed_at, run.heartbeat_at = "succeeded", now, now
    run.lease_token, run.lease_expires_at = None, None
    run.checkpoint = {**run.checkpoint, "cleanup": cleanup}
    add_audit(session, actor_user_id=run.requested_by, action="project.embedding_rebuild.succeeded", resource_type="project",
              resource_id=run.project_id, result="success", request_id=None,
              summary={"rebuild_run_id": str(run.id), "to_model_id": str(run.to_model_id), "versions": run.total_versions})
    return cleanup


def _fail(session: Session, run: ProjectEmbeddingRebuildRun, code: str, settings: Settings) -> None:
    """REEMB511-005 (Q511-3 A): back to the previous model and the old vectors; the new ones are dropped."""
    project = session.scalar(select(Project).where(Project.id == run.project_id).with_for_update())
    previous = (run.checkpoint or {}).get("previous_model_id")
    if project is not None and project.embedding_model_id == run.to_model_id:
        project.embedding_model_id = UUID(previous) if previous else run.from_model_id
    new_indexes: list[dict[str, str]] = []
    pending = list(session.scalars(select(EmbeddingBuild).where(EmbeddingBuild.project_id == run.project_id, EmbeddingBuild.status == PENDING_BUILD)))
    for build in pending:
        new_indexes.append({"index": build.index_name or "", "version_id": str(build.document_version_id), "project_id": str(build.project_id)})
        session.delete(build)
    now = datetime.now(UTC)
    run.status, run.completed_at, run.error_code = "failed", now, code[:100]
    run.lease_token, run.lease_expires_at = None, None
    run.checkpoint = {**(run.checkpoint or {}), "discard": new_indexes}
    add_audit(session, actor_user_id=run.requested_by, action="project.embedding_rebuild.failed", resource_type="project",
              resource_id=run.project_id, result="failed", request_id=None,
              summary={"rebuild_run_id": str(run.id), "error_code": run.error_code, "done_versions": run.done_versions,
                       "total_versions": run.total_versions, "restored_model_id": str(project.embedding_model_id) if project else None})
    session.flush()
    remaining = []
    for row in new_indexes:
        try:
            _delete_version_documents(settings, row["index"], UUID(row["project_id"]), UUID(row["version_id"]))
        except AppError:
            remaining.append(row)  # Unused documents in a new index are not searched; recovery retries them.
    run.checkpoint = {**run.checkpoint, "discard": remaining}


# --- cleanup and recovery ----------------------------------------------------------------------------------------

def _cleanup_old(factory, run_id: UUID, cleanup: list[dict[str, str]], settings: Settings) -> None:
    """D511-07: delete the old vectors after the switch. A failure leaves unused data that recovery deletes later."""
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
    """Queue a run whose worker stopped; settle queued runs that can no longer start (CHG-520 ARCH520-001)."""
    settings = settings or get_settings()
    now = datetime.now(UTC)
    stale = list(session.scalars(select(ProjectEmbeddingRebuildRun).where(ProjectEmbeddingRebuildRun.status == "running",
        ProjectEmbeddingRebuildRun.lease_expires_at < now).with_for_update(skip_locked=True).limit(5)))
    for run in stale:
        run.status, run.lease_token, run.lease_expires_at = "queued", None, None
        project = session.get(Project, run.project_id)
        _queue_event(session, run, project, now)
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
        elif not _has_live_event(session, run.id, now):
            _queue_event(session, run, project, now)  # The event was cancelled or its task was lost.
            settled += 1
    return len(stale) + settled


def _queue_event(session: Session, run: ProjectEmbeddingRebuildRun, project: Project | None, now: datetime) -> None:
    session.add(OutboxEvent(id=uuid4(), topic=TOPIC, aggregate_type="project_embedding_rebuild_run", aggregate_id=run.id,
        project_id=run.project_id, project_generation=project.work_generation if project else None,
        payload={"run_id": str(run.id), "project_id": str(run.project_id)}, status="pending", attempts=0,
        available_at=now, created_at=now))


def _has_live_event(session: Session, run_id: UUID, now: datetime) -> bool:
    """An event still waits for dispatch, or was dispatched recently enough that its task may still start."""
    return session.scalar(select(OutboxEvent.id).where(OutboxEvent.topic == TOPIC, OutboxEvent.aggregate_id == run_id,
        (OutboxEvent.status.in_(("pending", "dispatching")))
        | ((OutboxEvent.status == "dispatched") & (OutboxEvent.processed_at > now - REQUEUE_AFTER))).limit(1)) is not None


def retry_rebuild_cleanup(factory, settings: Settings | None = None, *, limit: int = 5) -> int:
    """CHG-520 REEMB520-002 (D511-07): retry deleting old vectors after a switch and new vectors after a failure."""
    settings = settings or get_settings()
    before = datetime.now(UTC) - CLEANUP_RETRY_AFTER
    with factory() as session:
        rows = session.execute(select(ProjectEmbeddingRebuildRun.id, ProjectEmbeddingRebuildRun.status, ProjectEmbeddingRebuildRun.checkpoint)
            .where(ProjectEmbeddingRebuildRun.completed_at < before,
                   ((ProjectEmbeddingRebuildRun.status == "succeeded")
                    & (func.jsonb_array_length(ProjectEmbeddingRebuildRun.checkpoint["cleanup"]) > 0))
                   | ((ProjectEmbeddingRebuildRun.status == "failed")
                      & (func.jsonb_array_length(ProjectEmbeddingRebuildRun.checkpoint["discard"]) > 0)))
            .order_by(ProjectEmbeddingRebuildRun.completed_at).limit(limit)).all()
    for run_id, status, checkpoint in rows:
        if status == "succeeded":
            _cleanup_old(factory, run_id, list((checkpoint or {}).get("cleanup") or []), settings)
        else:
            _discard_new(factory, run_id, list((checkpoint or {}).get("discard") or []), settings)
    return len(rows)


def _discard_new(factory, run_id: UUID, rows: list[dict[str, str]], settings: Settings) -> None:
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

