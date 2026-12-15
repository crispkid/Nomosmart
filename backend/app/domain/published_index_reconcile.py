"""CHG-602 SCOPE602-001/003: the published index holds only the live version of each document.

A document is live when it has a ready active manifest, the document is active and not deleted, and the manifest's
version is active. Searches then filter by project only (SCOPE602-002) instead of listing every live version.

Database commits come first; this module brings the index into line afterwards, through one idempotent step per
document: write the live version's chunks from the stored vectors when the index is missing them, then delete every
other version of the document from the published indexes. Publish, version switch and lifecycle changes enqueue it;
the deployment command `retire_unpublished_index_documents` runs it over every document (upgrade, drift repair).
Archived projects keep their documents: search already refuses archived projects (D602-06).
"""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import ActiveVersionManifest, Chunk, Document, DocumentVersion, EmbeddingBuild, OutboxEvent, Project

TOPIC = "published_index.reconcile_document"
logger = logging.getLogger(__name__)


def enqueue_published_index_reconcile(session: Session, *, project: Project, document_id: UUID) -> None:
    now = datetime.now(UTC)
    session.add(OutboxEvent(id=uuid4(), topic=TOPIC, aggregate_type="document", aggregate_id=document_id,
                            project_id=project.id, project_generation=project.work_generation,
                            payload={"document_id": str(document_id), "project_id": str(project.id),
                                     "project_generation": project.work_generation},
                            status="pending", attempts=0, available_at=now, created_at=now))


def live_published_version(session: Session, document: Document) -> tuple[DocumentVersion, ActiveVersionManifest] | None:
    if document.is_deleted or document.status != "active":
        return None
    manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document.id))
    if manifest is None or not manifest.index_ready or manifest.project_id != document.project_id:
        return None
    version = session.get(DocumentVersion, manifest.document_version_id)
    if version is None or version.status != "active" or version.document_id != document.id:
        return None
    return version, manifest


def published_index_pattern(settings: Settings) -> str:
    return f"{settings.opensearch_index_prefix}-published-profile-*".lower()


def reconcile_published_document(session: Session, document_id: UUID, settings: Settings) -> UUID | None:
    """Make the published indexes hold exactly the live version of one document. Returns the live version id."""
    from app.domain.review_publish import LiveOpenSearchPublishedAdapter

    adapter = LiveOpenSearchPublishedAdapter(settings)
    document = session.get(Document, document_id)
    live = live_published_version(session, document) if document is not None else None
    keep = None
    if live is not None:
        version, manifest = live
        _ensure_live_documents(session, adapter, settings, document, version, manifest)
        keep = version.id
    delete_other_versions(adapter, settings, document_id, keep)
    return keep


def delete_other_versions(adapter, settings: Settings, document_id: UUID, keep_version_id: UUID | None) -> None:
    query: dict = {"bool": {"filter": [{"term": {"index_scope": "published"}}, {"term": {"document_id": str(document_id)}}]}}
    if keep_version_id is not None:
        query["bool"]["must_not"] = [{"term": {"document_version_id": str(keep_version_id)}}]
    adapter.request("POST", f"{settings.opensearch_url.rstrip('/')}/{published_index_pattern(settings)}"
                            "/_delete_by_query?conflicts=proceed&refresh=true&allow_no_indices=true",
                    json.dumps({"query": query}).encode(), allow_missing=True, read_json=True, timeout=60)


def delete_version_documents(adapter, settings: Settings, version_id: UUID) -> None:
    query = {"bool": {"filter": [{"term": {"index_scope": "published"}}, {"term": {"document_version_id": str(version_id)}}]}}
    adapter.request("POST", f"{settings.opensearch_url.rstrip('/')}/{published_index_pattern(settings)}"
                            "/_delete_by_query?conflicts=proceed&refresh=true&allow_no_indices=true",
                    json.dumps({"query": query}).encode(), allow_missing=True, read_json=True, timeout=60)


def version_document_count(adapter, settings: Settings, index: str, version_id: UUID) -> int:
    """How many published documents of one version an index holds (0 when the index does not exist)."""
    body = {"query": {"bool": {"filter": [{"term": {"index_scope": "published"}}, {"term": {"document_version_id": str(version_id)}}]}}}
    result = adapter.request("POST", f"{settings.opensearch_url.rstrip('/')}/{index}/_count", json.dumps(body).encode(),
                             allow_missing=True, read_json=True)
    return int(result.get("count") or 0) if isinstance(result, dict) else 0


def write_version_from_stored_vectors(session: Session, adapter, *, project: Project, document: Document,
                                      version: DocumentVersion, build: EmbeddingBuild) -> list[Chunk]:
    """Write one published version's chunks from its stored vectors (no provider call)."""
    from app.core.errors import AppError
    from app.domain.embeddings import load_published_embeddings

    chunks = list(session.scalars(select(Chunk).where(Chunk.document_version_id == version.id, Chunk.status == "active")
                                  .order_by(Chunk.chunk_index)))
    if not chunks:
        raise AppError("publish_chunks_required", "Published version requires chunks", status_code=409)
    batch = load_published_embeddings(session, project=project, version=version, chunks=chunks, build=build)
    result = adapter.write_published_chunks(project_id=project.id, document=document, version=version, chunks=chunks,
                                            vectors=batch.vectors, profile=batch.profile)
    if len(result.document_ids) != len(chunks):
        raise AppError("published_index_verification_failed", "Published index chunk count does not match", status_code=502)
    return chunks


def _ensure_live_documents(session: Session, adapter, settings: Settings, document: Document,
                           version: DocumentVersion, manifest: ActiveVersionManifest) -> None:
    from app.domain.index_layout import published_index_for

    build = session.get(EmbeddingBuild, manifest.embedding_build_id) if manifest.embedding_build_id else None
    if build is None:
        logger.warning("published_index_reconcile_no_build", extra={"document_id": str(document.id)})
        return
    expected = session.query(Chunk).filter(Chunk.document_version_id == version.id, Chunk.status == "active").count()
    # CHG-604: the index of the profile's current layout (the layout upgrade switches it).
    index = published_index_for(session, settings.opensearch_index_prefix, build.embedding_profile_id)
    if version_document_count(adapter, settings, index, version.id) == expected:
        return
    project = session.get(Project, document.project_id)
    write_version_from_stored_vectors(session, adapter, project=project, document=document, version=version, build=build)


def retire_unpublished_index_documents(session_factory, settings: Settings, *, batch_size: int = 500) -> dict[str, int]:
    """SCOPE602-003: reconcile every document, in batches (upgrade cleanup; safe to run again)."""
    from app.domain.review_publish import LiveOpenSearchPublishedAdapter

    totals = {"documents": 0, "live": 0, "failed": 0}
    last: UUID | None = None
    while True:
        with session_factory() as session:
            statement = select(Document.id).order_by(Document.id).limit(batch_size)
            if last is not None:
                statement = statement.where(Document.id > last)
            ids = list(session.scalars(statement))
        if not ids:
            break
        for document_id in ids:
            with session_factory() as session:
                try:
                    keep = reconcile_published_document(session, document_id, settings)
                    session.commit()
                except Exception as exc:  # one document's failure must not stop the rest; it is counted and logged
                    session.rollback()
                    totals["failed"] += 1
                    logger.warning("published_index_reconcile_failed", extra={"document_id": str(document_id), "error": type(exc).__name__})
                    continue
            totals["documents"] += 1
            totals["live"] += keep is not None
        last = ids[-1]
    # Documents removed from the database entirely leave nothing to iterate; delete index documents whose document
    # no longer exists.
    _delete_orphans(session_factory, LiveOpenSearchPublishedAdapter(settings), settings)
    return totals


def _delete_orphans(session_factory, adapter, settings: Settings) -> None:
    base = settings.opensearch_url.rstrip("/")
    pattern = published_index_pattern(settings)
    after = None
    while True:
        body: dict = {"size": 0, "aggs": {"docs": {"composite": {"size": 500, "sources": [
            {"document_id": {"terms": {"field": "document_id"}}}], **({"after": after} if after else {})}}}}
        result = adapter.request("POST", f"{base}/{pattern}/_search?allow_no_indices=true", json.dumps(body).encode(),
                                 allow_missing=True, read_json=True, timeout=60)
        buckets = ((result or {}).get("aggregations") or {}).get("docs") or {}
        keys = [bucket["key"]["document_id"] for bucket in buckets.get("buckets") or []]
        if not keys:
            return
        with session_factory() as session:
            existing = {str(value) for value in session.scalars(select(Document.id).where(Document.id.in_([UUID(key) for key in keys])))}
        for key in keys:
            if key not in existing:
                delete_other_versions(adapter, settings, UUID(key), None)
        after = buckets.get("after_key")
        if not after:
            return
