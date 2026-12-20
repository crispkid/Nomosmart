"""CHG-604 LAYOUT604-001: move each Embedding Profile from index layout 1 to layout 3 without interrupting search.

Layout 1 indexes cannot be changed in place (engine, quantization, shards and `_source` are fixed when an index is
created), so each profile is rebuilt next to its old indexes from the vectors PostgreSQL keeps; no model is called:

1. create the profile's layout-3 published index and shared staging index;
2. write every live published document (and every staging target of the profile) from the stored vectors; each write
   is verified (bulk receipts, document count, `vector_checksum`);
3. in one transaction, switch the profile to layout 3 and point its references (staging URIs, embedding builds,
   content-update checkpoints) at the new indexes;
4. catch up: reconcile the live documents again (a publish during step 2 wrote the old index) and rewrite every
   staging target from PostgreSQL, moving any reference still in the old form;
5. delete the old published index and the old per-version staging indexes.

Until step 3 commits, search, publish and staging keep using layout 1. Every step can be repeated; a profile that
fails is logged and retried by the next run (Beat, `python -m app.deployment.rebuild_search_indexes`). A profile
already at layout 3 whose old published index still exists repeats steps 4 and 5.
"""
from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import (ActiveVersionManifest, Chunk, Document, DocumentContentUpdate, DocumentVersion, EmbeddingBuild,
                           EmbeddingBuildVector, EmbeddingProfile, Project)
from app.domain import index_layout

logger = logging.getLogger("nomosmart.index_layout_upgrade")
LOCK_KEY = (370, 604)
BATCH_SIZE = 200


class _AtLayout:
    """A read-only view of a profile at another index layout (the row itself changes only in step 3)."""

    def __init__(self, profile: EmbeddingProfile, layout: int) -> None:
        object.__setattr__(self, "_profile", profile)
        object.__setattr__(self, "index_layout", layout)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_profile"), name)


def upgrade_index_layouts(session_factory, settings: Settings) -> dict[str, int]:
    """Run the upgrade for every profile that needs it; returns counts. One run at a time (advisory lock)."""
    totals = {"profiles": 0, "switched": 0, "cleaned": 0, "failed": 0}
    with session_factory() as lock_session:
        if not lock_session.execute(text("SELECT pg_try_advisory_lock(:a, :b)"),
                                    {"a": LOCK_KEY[0], "b": LOCK_KEY[1]}).scalar():
            return totals
        try:
            with session_factory() as session:
                profiles = list(session.scalars(select(EmbeddingProfile.id).order_by(EmbeddingProfile.id)))
            for profile_id in profiles:
                try:
                    outcome = upgrade_profile(session_factory, settings, profile_id)
                except Exception as exc:  # one profile's failure must not stop the others; retried next run
                    totals["failed"] += 1
                    logger.warning("index_layout_upgrade_failed", extra={"embedding_profile_id": str(profile_id),
                                                                         "error": getattr(exc, "code", type(exc).__name__)})
                    continue
                if outcome is not None:
                    totals["profiles"] += 1
                    totals[outcome] += 1
        finally:
            lock_session.execute(text("SELECT pg_advisory_unlock(:a, :b)"), {"a": LOCK_KEY[0], "b": LOCK_KEY[1]})
            lock_session.commit()
    if totals["profiles"] or totals["failed"]:
        logger.info("index_layout_upgrade", extra=totals)
    return totals


def upgrade_profile(session_factory, settings: Settings, profile_id: UUID) -> str | None:
    """'switched' or 'cleaned' when work was done for the profile, None when it needed nothing."""
    from app.domain.review_publish import LiveOpenSearchPublishedAdapter

    adapter = LiveOpenSearchPublishedAdapter(settings)
    prefix = settings.opensearch_index_prefix
    with session_factory() as session:
        profile = session.get(EmbeddingProfile, profile_id)
        if profile is None:
            return None
        layout = index_layout.layout_of(profile)
    old_published = index_layout.published_index(prefix, profile_id, index_layout.LEGACY_LAYOUT)
    if layout >= index_layout.CURRENT_LAYOUT:
        if not _index_exists(adapter, old_published) and not _legacy_staging_refs(session_factory, settings, profile_id):
            return None
        _catch_up(session_factory, settings, profile_id)
        _delete_old_indexes(session_factory, settings, profile_id)
        return "cleaned"
    # Steps 1 and 2: build next to the old indexes; layout 1 keeps serving.
    with session_factory() as session:
        target = _AtLayout(session.get(EmbeddingProfile, profile_id), index_layout.CURRENT_LAYOUT)
        adapter._ensure_index(settings.opensearch_url.rstrip("/"),
                              index_layout.published_index(prefix, profile_id, index_layout.CURRENT_LAYOUT), target)
    _copy_published(session_factory, settings, profile_id)
    copied = _copy_staging(session_factory, settings, profile_id, update_references=False)
    # Step 3: switch.
    with session_factory() as session:
        profile = session.scalar(select(EmbeddingProfile).where(EmbeddingProfile.id == profile_id).with_for_update())
        if profile is None or index_layout.layout_of(profile) >= index_layout.CURRENT_LAYOUT:
            session.rollback()
            return None
        profile.index_layout = index_layout.CURRENT_LAYOUT
        new_published = index_layout.published_index(prefix, profile_id, index_layout.CURRENT_LAYOUT)
        for build in session.scalars(select(EmbeddingBuild).where(EmbeddingBuild.embedding_profile_id == profile_id,
                                                                  EmbeddingBuild.index_name == old_published)):
            build.index_name = new_published
        for version_id, old_ref, new_ref in copied:
            _point_references(session, version_id, old_ref, new_ref)
        session.commit()
    # Steps 4 and 5.
    _catch_up(session_factory, settings, profile_id)
    _delete_old_indexes(session_factory, settings, profile_id)
    return "switched"


# --- published documents -----------------------------------------------------------------------------------------

def _live_documents(session: Session, profile_id: UUID, after: UUID | None) -> list[UUID]:
    statement = (select(ActiveVersionManifest.document_id)
                 .join(EmbeddingBuild, EmbeddingBuild.id == ActiveVersionManifest.embedding_build_id)
                 .where(EmbeddingBuild.embedding_profile_id == profile_id, ActiveVersionManifest.index_ready.is_(True))
                 .order_by(ActiveVersionManifest.document_id).limit(BATCH_SIZE))
    if after is not None:
        statement = statement.where(ActiveVersionManifest.document_id > after)
    return list(session.scalars(statement))


def _copy_published(session_factory, settings: Settings, profile_id: UUID) -> None:
    """Step 2: write each live document of the profile into the layout-3 index from its stored vectors."""
    from app.domain.embeddings import load_published_embeddings
    from app.domain.published_index_reconcile import live_published_version, version_document_count
    from app.domain.review_publish import LiveOpenSearchPublishedAdapter

    adapter = LiveOpenSearchPublishedAdapter(settings)
    index = index_layout.published_index(settings.opensearch_index_prefix, profile_id, index_layout.CURRENT_LAYOUT)
    after = None
    while True:
        with session_factory() as session:
            documents = _live_documents(session, profile_id, after)
        if not documents:
            return
        for document_id in documents:
            with session_factory() as session:
                document = session.get(Document, document_id)
                live = live_published_version(session, document) if document is not None else None
                if live is None:
                    continue
                version, manifest = live
                build = session.get(EmbeddingBuild, manifest.embedding_build_id) if manifest.embedding_build_id else None
                if build is None or build.embedding_profile_id != profile_id:
                    continue
                chunks = _active_chunks(session, version.id)
                if not chunks or version_document_count(adapter, settings, index, version.id) == len(chunks):
                    continue
                batch = load_published_embeddings(session, project=session.get(Project, version.project_id),
                                                  version=version, chunks=chunks, build=build)
                target = _AtLayout(batch.profile, index_layout.CURRENT_LAYOUT)
                result = adapter.write_published_chunks(project_id=version.project_id, document=document, version=version,
                                                        chunks=chunks, vectors=batch.vectors, profile=target)
                _verify_checksums(adapter, settings, index, result.document_ids, batch.vectors)
        after = documents[-1]


def _verify_checksums(adapter, settings: Settings, index: str, document_ids: list[str], vectors: list[list[float]]) -> None:
    """Every written document is present and carries the checksum of the vector PostgreSQL keeps."""
    from app.domain.vector_checksum import vector_checksum

    for start in range(0, len(document_ids), 200):
        ids, group = document_ids[start:start + 200], vectors[start:start + 200]
        payload = adapter.request("POST", f"{settings.opensearch_url.rstrip('/')}/{index}/_mget?_source_includes=vector_checksum",
                                  json.dumps({"ids": ids}).encode(), read_json=True)
        rows = payload.get("docs") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or len(rows) != len(ids) or any(
                not isinstance(row, dict) or row.get("found") is not True or row.get("_id") != doc_id
                or (row.get("_source") or {}).get("vector_checksum") != vector_checksum(vector)
                for row, doc_id, vector in zip(rows, ids, group, strict=True)):
            raise AppError("index_layout_upgrade_unverified", "Rebuilt index documents do not match the stored vectors",
                           status_code=502)


# --- staging targets ---------------------------------------------------------------------------------------------

def _staging_versions(session: Session, profile_id: UUID, after: UUID | None) -> list[UUID]:
    statement = (select(DocumentVersion.id).where(DocumentVersion.embedding_profile_id == profile_id,
                                                  DocumentVersion.extraction_artifact_uri.like("opensearch://%"))
                 .order_by(DocumentVersion.id).limit(BATCH_SIZE))
    if after is not None:
        statement = statement.where(DocumentVersion.id > after)
    return list(session.scalars(statement))


def _copy_staging(session_factory, settings: Settings, profile_id: UUID, *,
                  update_references: bool) -> list[tuple[UUID, str, str]]:
    """Write each staging target of the profile into the shared staging index from its stored vectors.

    Returns (version id, old reference, new reference) for references still in the old form. With
    `update_references`, those references are moved in the same transaction as the write (after the switch)."""
    from app.domain.extraction_pipeline import LiveOpenSearchStagingIndexAdapter, staging_index_name

    prefix = settings.opensearch_index_prefix
    moved: list[tuple[UUID, str, str]] = []
    after = None
    while True:
        with session_factory() as session:
            versions = _staging_versions(session, profile_id, after)
        if not versions:
            return moved
        for version_id in versions:
            with session_factory() as session:
                version = session.get(DocumentVersion, version_id)
                ref = (version.extraction_artifact_uri or "").removeprefix("opensearch://")
                base = staging_index_name(prefix, version.project_id, version.id)
                if not ref or not index_layout.ref_belongs_to(ref, base):
                    continue
                staging = LiveOpenSearchStagingIndexAdapter(settings, index_override=ref)
                if not index_layout.is_shared(ref) and not _index_exists(staging, ref):
                    # CHG-615 FIXIDX615-001: the content is already gone (publish, expiry, cleanup), so nothing is carried
                    # over, but the reference still moves to the shared form, as a version published on layout 3 keeps
                    # it; otherwise the old-form reference blocks the removal of the old indexes forever.
                    target = _AtLayout(session.get(EmbeddingProfile, profile_id), index_layout.CURRENT_LAYOUT)
                    new_ref = index_layout.staging_ref(prefix, target, index_layout.ref_target(ref))
                    if update_references:
                        _point_references(session, version.id, ref, new_ref)
                        session.commit()
                    else:
                        moved.append((version.id, ref, new_ref))
                    continue
                build = session.scalar(select(EmbeddingBuild).where(
                    EmbeddingBuild.document_version_id == version.id, EmbeddingBuild.index_name == ref,
                    EmbeddingBuild.status.in_(("staged", "completed"))).order_by(EmbeddingBuild.build_revision.desc()).limit(1))
                chunks = _active_chunks(session, version.id)
                if build is None or not chunks:
                    continue
                rows = list(session.scalars(select(EmbeddingBuildVector).where(
                    EmbeddingBuildVector.embedding_build_id == build.id).order_by(EmbeddingBuildVector.chunk_index)))
                if [row.chunk_id for row in rows] != [chunk.id for chunk in chunks]:
                    continue  # the version changed since this build; its next staging write uses the new layout
                profile = session.get(EmbeddingProfile, build.embedding_profile_id)
                target = _AtLayout(profile, index_layout.CURRENT_LAYOUT)
                new_ref = index_layout.staging_ref(prefix, target, index_layout.ref_target(ref))
                project = session.get(Project, version.project_id)
                document = session.get(Document, version.document_id)
                LiveOpenSearchStagingIndexAdapter(settings, index_override=new_ref).write_chunks(
                    project=project, document=document, version=version, chunks=chunks,
                    vectors=[row.vector for row in rows], profile=target)
                if new_ref != ref:
                    if update_references:
                        _point_references(session, version.id, ref, new_ref)
                        session.commit()
                    else:
                        moved.append((version.id, ref, new_ref))
        after = versions[-1]


def _point_references(session: Session, version_id: UUID, old_ref: str, new_ref: str) -> None:
    version = session.scalar(select(DocumentVersion).where(DocumentVersion.id == version_id).with_for_update())
    if version is not None and version.extraction_artifact_uri == "opensearch://" + old_ref:
        version.extraction_artifact_uri = "opensearch://" + new_ref
    for build in session.scalars(select(EmbeddingBuild).where(EmbeddingBuild.document_version_id == version_id,
                                                              EmbeddingBuild.index_name == old_ref)):
        build.index_name = new_ref
    for job in session.scalars(select(DocumentContentUpdate).where(DocumentContentUpdate.document_version_id == version_id)):
        if (job.checkpoint or {}).get("staging_index") == old_ref:
            job.checkpoint = {**job.checkpoint, "staging_index": new_ref}


def _legacy_staging_refs(session_factory, settings: Settings, profile_id: UUID) -> bool:
    with session_factory() as session:
        return session.scalar(select(DocumentVersion.id).where(
            DocumentVersion.embedding_profile_id == profile_id,
            DocumentVersion.extraction_artifact_uri.like("opensearch://%"),
            DocumentVersion.extraction_artifact_uri.not_like("%" + index_layout.REF_SEPARATOR + "%")).limit(1)) is not None


# --- catch-up and old-index removal ------------------------------------------------------------------------------

def _catch_up(session_factory, settings: Settings, profile_id: UUID) -> None:
    """Step 4: writes made through layout 1 during the copy reach the new indexes."""
    from app.domain.published_index_reconcile import reconcile_published_document

    after = None
    while True:
        with session_factory() as session:
            documents = _live_documents(session, profile_id, after)
        if not documents:
            break
        for document_id in documents:
            with session_factory() as session:
                reconcile_published_document(session, document_id, settings)
                session.commit()
        after = documents[-1]
    _copy_staging(session_factory, settings, profile_id, update_references=True)


def _delete_old_indexes(session_factory, settings: Settings, profile_id: UUID) -> None:
    """Step 5: the old published index and every old per-version staging index of the profile's versions."""
    from app.domain.extraction_pipeline import LiveOpenSearchStagingIndexAdapter, staging_index_name
    from app.domain.index_residue import discover_indices, verify_external_owner
    from app.domain.review_publish import LiveOpenSearchPublishedAdapter

    if _legacy_staging_refs(session_factory, settings, profile_id):
        raise AppError("index_layout_upgrade_unverified", "Staging references still use the old layout", status_code=409)
    prefix = settings.opensearch_index_prefix
    adapter = LiveOpenSearchPublishedAdapter(settings)
    adapter.request("DELETE", f"{settings.opensearch_url.rstrip('/')}/"
                    f"{index_layout.published_index(prefix, profile_id, index_layout.LEGACY_LAYOUT)}", allow_missing=True)
    staging = LiveOpenSearchStagingIndexAdapter(settings)
    after = None
    while True:
        with session_factory() as session:
            statement = (select(DocumentVersion).where(DocumentVersion.embedding_profile_id == profile_id)
                         .order_by(DocumentVersion.id).limit(BATCH_SIZE))
            if after is not None:
                statement = statement.where(DocumentVersion.id > after)
            versions = [(row.id, row.project_id, row.document_id) for row in session.scalars(statement)]
        if not versions:
            return
        for version_id, project_id, document_id in versions:
            base = staging_index_name(prefix, project_id, version_id)
            for name in sorted(discover_indices(staging, base)):
                if index_layout.is_shared(name):
                    continue
                try:
                    if verify_external_owner(staging, name, project_id, document_id, version_id, known=True):
                        index_layout.ref_delete(staging, name, project_id=project_id, version_id=version_id)
                except AppError as exc:
                    if exc.code != "content_cleanup_protected":
                        raise
                    # Ownership in doubt: keep the data (the residue cleanups apply their own checks later).
                    logger.warning("index_layout_old_index_kept", extra={"document_version_id": str(version_id)})
        after = versions[-1][0]


# --- helpers -----------------------------------------------------------------------------------------------------

def _active_chunks(session: Session, version_id: UUID) -> list[Chunk]:
    return list(session.scalars(select(Chunk).where(Chunk.document_version_id == version_id, Chunk.status == "active")
                                .order_by(Chunk.chunk_index)))


def _index_exists(adapter, index: str) -> bool:
    return adapter.request("GET", f"{adapter.settings.opensearch_url.rstrip('/')}/{index_layout.split_ref(index)[0]}",
                           allow_missing=True, read_json=True) is not None

