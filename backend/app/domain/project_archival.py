from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError, error_code
from app.db.models import (
    AIModelUsageEvent,
    ActiveVersionManifest,
    ApprovalRequest,
    ApprovalTask,
    ChatRecord,
    Chunk,
    ChunkReference,
    ChunkTag,
    DataConnection,
    DataSyncRun,
    Document,
    DocumentContentState,
    DocumentContentUpdate,
    DocumentReference,
    DocumentReferenceEvent,
    DocumentVersion,
    DocumentVersionStation,
    DocumentVersionTag,
    EmbeddingBuild,
    EmbeddingBuildVector,
    FileScanRun,
    FileProcessingExecution,
    FileProcessingTask,
    OCRDocumentReceipt,
    GraphSyncJob,
    IntegrationClientProjectScope,
    OutboxEvent,
    PipelineRun,
    PipelineRunStep,
    Project,
    ProjectArchiveRun,
    ReviewRecord,
    StagingRetentionJob,
    Tag,
    ValidationRun,
    ValidationRunItem,
)
from app.domain.review_publish import LiveNeo4jGraphSyncAdapter, LiveOpenSearchPublishedAdapter
from app.integrations.s3_storage import S3ObjectStorage
from app.services.audit import add_audit


ARCHIVE_CLEANUP_TOPIC = "project.archive.cleanup.requested"
COMPLETED_VERSION_STATUSES = ("active", "inactive")


def completed_version_clause():
    return DocumentVersion.published_at.is_not(None), DocumentVersion.status.in_(COMPLETED_VERSION_STATUSES)


def _unfinished_clause(project_id: UUID):
    """A version of the project that is not a completed (published, active or inactive) version."""
    return and_(DocumentVersion.project_id == project_id,
                or_(DocumentVersion.published_at.is_(None), DocumentVersion.status.not_in(COMPLETED_VERSION_STATUSES)))


def _unfinished_ids(project_id: UUID):
    return select(DocumentVersion.id).where(_unfinished_clause(project_id))


def archive_impact(session: Session, project: Project) -> dict[str, int | str | UUID]:
    """ARCHIMPACT609-001: the same numbers as before, from aggregate queries; versions are read a page at a time."""
    pid = project.id
    unfinished = _unfinished_clause(pid)
    completed = and_(DocumentVersion.project_id == pid, *completed_version_clause())

    def count(*columns, where) -> int:
        return int(session.scalar(select(*columns).where(where)) or 0)

    completed_elsewhere = select(1).where(DocumentVersion.document_id == Document.id, *completed_version_clause()).exists()
    deleted_documents = int(session.scalar(select(func.count()).select_from(Document).where(
        Document.id.in_(select(DocumentVersion.document_id).where(unfinished)), ~completed_elsewhere)) or 0)
    staging = count(func.count(func.distinct(DocumentVersion.extraction_artifact_uri)),
                    where=and_(unfinished, DocumentVersion.extraction_artifact_uri.like("opensearch://%")))
    pipelines = int(session.scalar(select(func.count()).select_from(PipelineRun).where(
        PipelineRun.project_id == pid, or_(PipelineRun.document_version_id.in_(_unfinished_ids(pid)), PipelineRun.status != "completed"))) or 0)
    syncs = int(session.scalar(select(func.count()).select_from(DataSyncRun).join(DataConnection, DataConnection.id == DataSyncRun.data_connection_id).where(
        DataConnection.project_id == pid,
        or_(DataSyncRun.document_version_id.in_(_unfinished_ids(pid)), DataSyncRun.status.not_in(("success", "unchanged"))))) or 0)
    validations = int(session.scalar(select(func.count()).select_from(ValidationRun).where(
        ValidationRun.project_id == pid, or_(ValidationRun.document_version_id.in_(_unfinished_ids(pid)), ValidationRun.status != "completed"))) or 0)

    def for_unfinished(model, column) -> int:
        return int(session.scalar(select(func.count()).select_from(model).where(column.in_(_unfinished_ids(pid)))) or 0)

    files: set[tuple[str, str]] = set()
    for page in _unfinished_groups(session, pid, IMPACT_DOCUMENT_PAGE):
        files |= _unfinished_object_targets(session, page)
    return {
        "project_id": pid,
        "project_name": project.name,
        "lock_version": project.lock_version,
        "completed_document_count": count(func.count(func.distinct(DocumentVersion.document_id)), where=completed),
        "completed_version_count": count(func.count(), where=completed),
        "unfinished_version_count": count(func.count(), where=unfinished),
        "unfinished_document_count": count(func.count(func.distinct(DocumentVersion.document_id)), where=unfinished),
        "deleted_document_count": deleted_documents,
        "unfinished_file_count": len(files),
        "unfinished_pipeline_count": pipelines,
        "unfinished_sync_count": syncs,
        "unfinished_validation_count": validations,
        "unfinished_approval_count": for_unfinished(ApprovalRequest, ApprovalRequest.document_version_id),
        "unfinished_staging_index_count": staging,
        "unfinished_embedding_build_count": for_unfinished(EmbeddingBuild, EmbeddingBuild.document_version_id),
        "unfinished_graph_count": for_unfinished(GraphSyncJob, GraphSyncJob.document_version_id),
    }


# ARCHBATCH609-001: the cleanup takes the unfinished versions of up to this many documents at a time (a document's
# versions always stay in one group) and deletes rows of one table at most this many at a time (D609-02).
ARCHIVE_DOCUMENT_GROUP = 200
ARCHIVE_ROW_BATCH = 5000
IMPACT_DOCUMENT_PAGE = 1000


def _unfinished_groups(session: Session, project_id: UUID, size: int, *, after: UUID | None = None):
    """Unfinished versions of the next `size` documents, in document order, as long as there are any."""
    while True:
        query = select(DocumentVersion.document_id).where(_unfinished_clause(project_id))
        if after is not None:
            query = query.where(DocumentVersion.document_id > after)
        document_ids = list(session.scalars(query.group_by(DocumentVersion.document_id).order_by(DocumentVersion.document_id).limit(size)))
        if not document_ids:
            return
        yield list(session.scalars(select(DocumentVersion).where(_unfinished_clause(project_id), DocumentVersion.document_id.in_(document_ids))
                                   .order_by(DocumentVersion.document_id, DocumentVersion.id)))
        after = document_ids[-1]


def _batched(session: Session, model, where, values: dict | None = None) -> int:
    """Delete (or, with `values`, update) the rows matching `where`, at most ARCHIVE_ROW_BATCH per statement.

    An update must clear what `where` matches, or the loop would see the same rows again."""
    total = 0
    while True:
        ids = select(model.id).where(where).limit(ARCHIVE_ROW_BATCH).scalar_subquery()
        statement = delete(model) if values is None else update(model).values(**values)
        changed = session.execute(statement.where(model.id.in_(ids)).execution_options(synchronize_session=False)).rowcount
        total += changed
        if changed < ARCHIVE_ROW_BATCH:
            return total


def begin_project_archive(
    session: Session,
    *,
    project_id: UUID,
    actor_user_id: UUID,
    lock_version: int,
    confirmation_name: str,
    request_id: str | None,
) -> Project:
    project = session.scalar(select(Project).where(Project.id == project_id).with_for_update())
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    if project.status == "archived":
        if confirmation_name != project.name:
            raise AppError("project_confirmation_mismatch", "Project name confirmation does not match", status_code=422)
        return project
    if project.lock_version != lock_version:
        raise AppError("stale_project_version", "Project was changed by another request", status_code=409)
    if confirmation_name != project.name:
        raise AppError("project_confirmation_mismatch", "Project name confirmation does not match", status_code=422)
    # CHG-520 ARCH520-001: archiving is a project write; it waits for the project's rebuild (REEMB511-004).
    from app.domain.embedding_rebuild import require_project_not_rebuilding
    require_project_not_rebuilding(session, project.id)

    impact = archive_impact(session, project)
    now = datetime.now(UTC)
    project.status = "archived"
    project.work_generation += 1
    project.archived_at = now
    project.archived_by = actor_user_id
    project.lock_version += 1
    project.updated_at = now

    from app.domain.staging_retention import cancel_project_jobs
    cancel_project_jobs(session, project.id)

    session.execute(
        update(DataConnection)
        .where(DataConnection.project_id == project.id)
        .values(enabled=False, next_run_at=None, credential_encrypted=None, credential_secret_ref=None, updated_at=now)
    )
    session.execute(delete(IntegrationClientProjectScope).where(IntegrationClientProjectScope.project_id == project.id))
    session.execute(update(DocumentReference).where(DocumentReference.source_project_id == project.id).values(status="source_archived", updated_at=now))

    run = ProjectArchiveRun(
        id=uuid4(),
        project_id=project.id,
        status="queued",
        requested_by=actor_user_id,
        project_generation=project.work_generation,
        queued_at=now,
        unfinished_version_count=int(impact["unfinished_version_count"]),
        checkpoint={"impact": {key: value for key, value in impact.items() if key not in {"project_id", "project_name"}}},
    )
    session.add(run)
    session.add(
        OutboxEvent(
            id=uuid4(),
            topic=ARCHIVE_CLEANUP_TOPIC,
            aggregate_type="project_archive_run",
            aggregate_id=run.id,
            project_id=project.id,
            project_generation=project.work_generation,
            payload={"run_id": str(run.id), "project_id": str(project.id), "project_generation": project.work_generation},
            status="pending",
            attempts=0,
            available_at=now,
            created_at=now,
        )
    )
    add_audit(
        session,
        actor_user_id=actor_user_id,
        action="project.archive.requested",
        resource_type="project",
        resource_id=project.id,
        result="success",
        request_id=request_id,
        summary={"archive_run_id": str(run.id), **{key: value for key, value in impact.items() if key not in {"project_id", "project_name"}}},
    )
    return project


def retry_project_archive_cleanup(session: Session, *, project: Project, actor_user_id: UUID, request_id: str | None) -> ProjectArchiveRun:
    run = session.scalar(select(ProjectArchiveRun).where(ProjectArchiveRun.project_id == project.id).order_by(ProjectArchiveRun.queued_at.desc(), ProjectArchiveRun.id.desc()).with_for_update().limit(1))
    if run is None or run.status != "failed":
        raise AppError("archive_cleanup_not_retryable", "Archive cleanup is not in a retryable state", status_code=409)
    now = datetime.now(UTC)
    run.status = "queued"
    run.queued_at = now
    run.completed_at = None
    run.error_code = None
    run.error_message = None
    session.add(OutboxEvent(id=uuid4(), topic=ARCHIVE_CLEANUP_TOPIC, aggregate_type="project_archive_run", aggregate_id=run.id, project_id=project.id, project_generation=run.project_generation, payload={"run_id": str(run.id), "project_id": str(project.id), "project_generation": run.project_generation}, status="pending", attempts=0, available_at=now, created_at=now))
    add_audit(session, actor_user_id=actor_user_id, action="project.archive.cleanup.retried", resource_type="project", resource_id=project.id, result="success", request_id=request_id, summary={"archive_run_id": str(run.id), "next_attempt": run.attempt + 1})
    return run


def execute_project_archive_cleanup(session: Session, *, settings: Settings, run_id: UUID) -> None:
    run = session.scalar(select(ProjectArchiveRun).where(ProjectArchiveRun.id == run_id).with_for_update())
    if run is None or run.status == "completed":
        return
    now = datetime.now(UTC)
    if run.status == "running" and run.lease_expires_at is not None and run.lease_expires_at > now:
        return
    project = session.get(Project, run.project_id)
    if project is None or project.status != "archived" or project.work_generation != run.project_generation:
        _fail_run(session, run, "archive_project_state_invalid")
        session.commit()
        return

    token = uuid4()
    project_id = project.id
    run.status = "running"
    run.started_at = run.started_at or now
    run.heartbeat_at = now
    run.lease_token = token
    run.lease_expires_at = now + ARCHIVE_LEASE
    run.attempt += 1
    run.error_code = None
    run.error_message = None
    session.commit()

    try:
        # ARCHBATCH609-001/002: one committed group at a time; a retry finds only what earlier attempts left.
        for group in _unfinished_groups(session, project_id, ARCHIVE_DOCUMENT_GROUP):
            started = time.monotonic()
            _assert_archive_cleanup_safe(session, project_id, group, cleanup_run_id=run_id)
            deleted_s3 = _delete_unfinished_s3_objects(settings, session, group)
            _renew_archive_lease(session, run_id, token)
            deleted_search = _delete_unfinished_search_artifacts(settings, group, session=session)
            _renew_archive_lease(session, run_id, token)
            deleted_graph = _delete_unfinished_graph_artifacts(settings, group)
            _renew_archive_lease(session, run_id, token)
            counts = _purge_version_group(session, project_id, group, cleanup_run_id=run_id)
            run = _owned_run(session, run_id, token)
            if run is None:
                return
            run.deleted_version_count += counts["versions"]
            run.deleted_document_count += counts["documents"]
            run.deleted_s3_object_count += deleted_s3
            run.deleted_search_document_count += deleted_search
            run.deleted_graph_version_count += deleted_graph
            progress = dict((run.checkpoint or {}).get("progress") or {})
            progress["groups"] = int(progress.get("groups", 0)) + 1
            progress["max_group_seconds"] = round(max(float(progress.get("max_group_seconds", 0)), time.monotonic() - started), 2)
            run.checkpoint = {**(run.checkpoint or {}), "progress": progress}
            run.heartbeat_at = datetime.now(UTC)
            run.lease_expires_at = run.heartbeat_at + ARCHIVE_LEASE
            session.commit()
        _assert_archive_cleanup_safe(session, project_id, [], cleanup_run_id=run_id)
        if session.scalar(select(DocumentVersion.id).where(_unfinished_clause(project_id)).limit(1)) is not None:
            raise AppError("archive_cleanup_incomplete", "Unfinished versions remain after the archive cleanup", status_code=409)
        _purge_project_leftovers(session, project_id)
        _delete_unused_project_tags(session, project_id)
        run = _owned_run(session, run_id, token)
        if run is None:
            return
        run.status = "completed"
        run.completed_at = datetime.now(UTC)
        run.heartbeat_at = run.completed_at
        run.lease_token = None
        run.lease_expires_at = None
        run.checkpoint = {**(run.checkpoint or {}), "completed": True}
        add_audit(session, actor_user_id=run.requested_by, action="project.archive.cleanup.completed", resource_type="project", resource_id=project_id, result="success", request_id=None,
                  summary={"archive_run_id": str(run.id), "versions": run.deleted_version_count, "documents": run.deleted_document_count,
                           "s3_objects": run.deleted_s3_object_count, "search_artifacts": run.deleted_search_document_count,
                           "graph_versions": run.deleted_graph_version_count})
        session.commit()
    except Exception as exc:
        session.rollback()
        if error_code(exc, "") == "archive_cleanup_lease_lost":
            return
        run = session.scalar(select(ProjectArchiveRun).where(ProjectArchiveRun.id == run_id).with_for_update())
        if run is not None and run.lease_token == token:
            _fail_run(session, run, error_code(exc, "project_archive_cleanup_failed"))
            add_audit(session, actor_user_id=run.requested_by, action="project.archive.cleanup.failed", resource_type="project", resource_id=run.project_id, result="failed", request_id=None, summary={"archive_run_id": str(run.id), "error_code": run.error_code, "attempt": run.attempt})
            session.commit()
        raise


def _owned_run(session: Session, run_id: UUID, token: UUID) -> ProjectArchiveRun | None:
    """The run, locked, while this worker still owns it; otherwise roll back the uncommitted group (CHG-520 ARCH520-003)."""
    run = session.scalar(select(ProjectArchiveRun).where(ProjectArchiveRun.id == run_id).with_for_update().execution_options(populate_existing=True))
    if run is None or run.status != "running" or run.lease_token != token:
        session.rollback()
        return None
    return run


ARCHIVE_LEASE = timedelta(hours=1)


def _renew_archive_lease(session: Session, run_id: UUID, token: UUID) -> None:
    """CHG-520 ARCH520-003: extend the lease in its own transaction; the cleanup's own work stays uncommitted."""
    now = datetime.now(UTC)
    with Session(bind=session.get_bind()) as heartbeat:
        renewed = heartbeat.execute(update(ProjectArchiveRun).where(ProjectArchiveRun.id == run_id, ProjectArchiveRun.status == "running",
            ProjectArchiveRun.lease_token == token).values(heartbeat_at=now, lease_expires_at=now + ARCHIVE_LEASE)).rowcount
        heartbeat.commit()
    if not renewed:
        raise AppError("archive_cleanup_lease_lost", "The archive cleanup was taken over by another worker", status_code=409)


def recover_stale_project_archive_runs(session: Session) -> int:
    now = datetime.now(UTC)
    stale_runs = list(session.scalars(select(ProjectArchiveRun).where(ProjectArchiveRun.status == "running", ProjectArchiveRun.lease_expires_at < now).with_for_update(skip_locked=True).limit(20)))
    for run in stale_runs:
        run.status = "queued"
        run.queued_at = now
        run.lease_token = None
        run.lease_expires_at = None
        run.error_code = "archive_cleanup_lease_expired"
        run.error_message = "Archive cleanup lease expired and was queued again"
        session.add(OutboxEvent(id=uuid4(), topic=ARCHIVE_CLEANUP_TOPIC, aggregate_type="project_archive_run", aggregate_id=run.id, project_id=run.project_id, project_generation=run.project_generation, payload={"run_id": str(run.id), "project_id": str(run.project_id), "project_generation": run.project_generation}, status="pending", attempts=0, available_at=now, created_at=now))
    return len(stale_runs)


def _unfinished_versions(session: Session, project_id: UUID) -> list[DocumentVersion]:
    return list(session.scalars(select(DocumentVersion).where(_unfinished_clause(project_id)).order_by(DocumentVersion.document_id, DocumentVersion.id)))


def _object_references(session: Session, versions: list[DocumentVersion]) -> set[tuple[str, str]]:
    refs: set[tuple[str, str]] = set()
    version_ids = [version.id for version in versions]
    for version in versions:
        if version.storage_bucket and version.storage_key:
            refs.add((version.storage_bucket, version.storage_key))
        for uri in (version.original_snapshot_uri, version.markdown_artifact_uri, version.extraction_artifact_uri):
            parsed = _s3_uri(uri)
            if parsed:
                refs.add(parsed)
    if not version_ids:
        return refs
    for scan in session.scalars(select(FileScanRun).where(FileScanRun.document_version_id.in_(version_ids))):
        if scan.quarantine_bucket and scan.quarantine_key:
            refs.add((scan.quarantine_bucket, scan.quarantine_key))
        if scan.accepted_bucket and scan.accepted_key:
            refs.add((scan.accepted_bucket, scan.accepted_key))
    pipeline_refs = session.execute(
        select(PipelineRunStep.input_artifact_ref, PipelineRunStep.output_artifact_ref)
        .join(PipelineRun, PipelineRun.id == PipelineRunStep.run_id)
        .where(PipelineRun.document_version_id.in_(version_ids))
    )
    for input_ref, output_ref in pipeline_refs:
        for uri in (input_ref, output_ref):
            parsed = _s3_uri(uri)
            if parsed:
                refs.add(parsed)
    for receipt in session.scalars(select(OCRDocumentReceipt).where(
            OCRDocumentReceipt.document_version_id.in_(version_ids), OCRDocumentReceipt.content_removed_at.is_(None))):
        for uri in (receipt.response_artifact_uri, receipt.output_artifact_uri):
            parsed = _s3_uri(uri)
            if parsed:
                refs.add(parsed)
    return refs


def _s3_uri(uri: str | None) -> tuple[str, str] | None:
    if not uri or not uri.startswith("s3://"):
        return None
    parsed = urlparse(uri)
    key = parsed.path.lstrip("/")
    return (parsed.netloc, key) if parsed.netloc and key else None


_REFERENCE_BATCH = 500


def _object_document(project_id: UUID, key: str) -> UUID | None:
    """The document a key of this project's storage layout belongs to (`projects/{project}/documents/{document}/…`,
    after any configured prefix); None for any other key, which this project's cleanup never deletes."""
    marker = f"projects/{project_id}/documents/"
    at = key.find(marker)
    if at < 0:
        return None
    try:
        return UUID(key[at + len(marker):].split("/", 1)[0])
    except ValueError:
        return None


def _related_versions(session: Session, project_id: UUID, document_ids: set[UUID]) -> list[DocumentVersion]:
    """Versions other than this project's unfinished ones that can share an object or staging reference with the given
    documents: their other versions (re-extraction reuses the source object) and versions in any project built from
    them (references reuse the source snapshot, CHG-609 D609-06). Both lookups use an index."""
    found: list[DocumentVersion] = []
    ordered = sorted(document_ids)
    for start in range(0, len(ordered), _REFERENCE_BATCH):
        batch = ordered[start:start + _REFERENCE_BATCH]
        found += session.scalars(select(DocumentVersion).where(
            or_(DocumentVersion.document_id.in_(batch), DocumentVersion.source_document_id.in_(batch)),
            ~_unfinished_clause(project_id)))
    return found


def _retained_object_references(session: Session, project_id: UUID, candidates: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """ARCHKEEP609-001: which candidates of this project's storage another version still uses, by the rules of
    _object_references. Only the candidates' documents and the versions built from them are read, never the system."""
    document_ids = {document for _, key in candidates if (document := _object_document(project_id, key)) is not None}
    if not document_ids:
        return set()
    return _object_references(session, _related_versions(session, project_id, document_ids)) & candidates


def _unfinished_object_targets(session: Session, unfinished: list[DocumentVersion], retained: list[DocumentVersion] | None = None) -> set[tuple[str, str]]:
    """Objects of the unfinished versions that no other version references. `retained` names the other versions
    explicitly; by default only objects in the project's own storage are targets (ARCHKEEP609-001) and the versions
    that may share them are looked up per document."""
    candidates = _object_references(session, unfinished)
    if retained is not None:
        return candidates - _object_references(session, retained)
    if not unfinished:
        return set()
    project_id = unfinished[0].project_id
    own = {pair for pair in candidates if _object_document(project_id, pair[1]) is not None}
    return own - _retained_object_references(session, project_id, own)


def _delete_unfinished_s3_objects(settings: Settings, session: Session, unfinished: list[DocumentVersion], retained: list[DocumentVersion] | None = None) -> int:
    targets = _unfinished_object_targets(session, unfinished, retained)
    storage = S3ObjectStorage(settings)
    by_bucket: dict[str, list[str]] = {}
    for bucket, key in sorted(targets):
        by_bucket.setdefault(bucket, []).append(key)
    # S3CLIENT538-001: DeleteObjects in batches of at most 1000 keys; any failed key fails the cleanup as before.
    for bucket, keys in by_bucket.items():
        storage.delete_objects(bucket=bucket, keys=keys)
    for bucket, key in sorted(targets):
        try:
            storage.object_status(bucket=bucket, key=key)
        except AppError as exc:
            if exc.code == "s3_object_missing":
                continue
            raise
        raise AppError("project_archive_s3_delete_unverified", "Archived project object still exists after deletion", status_code=503)
    return len(targets)


def _delete_unfinished_search_artifacts(settings: Settings, unfinished: list[DocumentVersion], retained: list[DocumentVersion] | None = None,
                                        *, session: Session | None = None) -> int:
    candidates = [version for version in unfinished if version.extraction_artifact_uri and version.extraction_artifact_uri.startswith("opensearch://")]
    if retained is not None:
        retained_uris = {version.extraction_artifact_uri for version in retained if version.extraction_artifact_uri}
    elif session is None:
        raise TypeError("session is required when retained versions are not given")
    elif candidates:
        # ARCHKEEP609-001: a staging reference is shared only within a document or with versions built from it.
        related = _related_versions(session, candidates[0].project_id, {version.document_id for version in candidates})
        retained_uris = {version.extraction_artifact_uri for version in related if version.extraction_artifact_uri}
    else:
        retained_uris = set()
    targets = [version for version in candidates if version.extraction_artifact_uri not in retained_uris]
    adapter = LiveOpenSearchPublishedAdapter(settings)
    for version in targets:
        adapter.delete_staging_documents(version=version)
        if adapter.staging_index_exists(version=version):
            raise AppError("project_archive_index_delete_unverified", "Archived project staging index still exists after deletion", status_code=503)
    return len(targets)


def _delete_unfinished_graph_artifacts(settings: Settings, unfinished: list[DocumentVersion]) -> int:
    adapter = LiveNeo4jGraphSyncAdapter(settings)
    for version in unfinished:
        adapter.delete_version(version_id=version.id)
    return len(unfinished)


def _assert_archive_cleanup_safe(session: Session, project_id: UUID, versions: list[DocumentVersion],
                                 *, cleanup_run_id: UUID) -> list[FileProcessingExecution]:
    """Fence all destructive IO with durable business and paid-call stop evidence."""
    project = session.scalar(select(Project).where(Project.id == project_id).with_for_update()
                             .execution_options(populate_existing=True))
    cleanup = session.get(ProjectArchiveRun, cleanup_run_id, populate_existing=True)
    if (project is None or project.status != "archived" or cleanup is None
            or cleanup.project_id != project_id or cleanup.project_generation != project.work_generation
            or cleanup.status not in {"queued", "running"}):
        raise AppError("archive_project_state_invalid", "Archive ownership changed", status_code=409)
    version_ids = [v.id for v in versions]
    actual = list(session.scalars(select(DocumentVersion).where(DocumentVersion.id.in_(version_ids))
                                 .order_by(DocumentVersion.id).with_for_update().execution_options(populate_existing=True)))
    if (len(actual) != len(version_ids) or any(v.project_id != project_id or
            (v.published_at is not None and v.status in COMPLETED_VERSION_STATUSES) for v in actual)):
        raise AppError("archive_content_scope_changed", "Archive content scope changed", status_code=409)
    from app.domain.ocr_document_receipts import require_no_unknown_call
    for version in actual:
        require_no_unknown_call(session, version.id)
    executions = list(session.scalars(select(FileProcessingExecution).where(
        FileProcessingExecution.document_version_id.in_(version_ids)).order_by(FileProcessingExecution.id)
        .with_for_update().execution_options(populate_existing=True)))
    execution_ids = {e.id for e in executions}
    for row in executions:
        proof = row.stop_evidence or {}
        expected_source = "worker" if row.kind == "document" else "local_process" if row.profile == "worker-local-v1" else "runtime"
        if (row.released_at is None or row.state not in {"completed", "failed", "cancelled"}
                or proof.get("generation") != str(row.generation) or proof.get("stopped") is not True
                or proof.get("cleanup_confirmed") is not True or proof.get("source") != expected_source
                or (row.parent_id is not None and row.parent_id not in execution_ids)):
            raise AppError("archive_work_stop_unconfirmed", "Document work is not confirmed stopped", status_code=409)
    if execution_ids and session.scalar(select(FileProcessingExecution.id).where(
            FileProcessingExecution.parent_id.in_(execution_ids), FileProcessingExecution.id.not_in(execution_ids)).limit(1)):
        raise AppError("archive_work_scope_changed", "A child execution belongs to another scope", status_code=409)
    tasks = list(session.scalars(select(FileProcessingTask).where(FileProcessingTask.execution_id.in_(execution_ids))
                                .with_for_update().execution_options(populate_existing=True)))
    if any(t.state != "finalized" or t.finished_at is None or not t.completion_receipt for t in tasks):
        raise AppError("archive_work_stop_unconfirmed", "A document task is not finalized", status_code=409)
    active_without_execution = session.scalar(select(PipelineRun.id).where(
        PipelineRun.document_version_id.in_(version_ids), PipelineRun.status == "running",
        PipelineRun.id.not_in({e.run_id for e in executions})).limit(1))
    if active_without_execution is not None:
        raise AppError("archive_work_stop_unconfirmed", "Historical work is not confirmed stopped", status_code=409)
    return executions


def _purge_unfinished_database_rows(session: Session, project_id: UUID, versions: list[DocumentVersion], *, cleanup_run_id: UUID) -> dict[str, int]:
    """All database rows of the given unfinished versions, the project's other unfinished runs and its unused tags."""
    counts = _purge_version_group(session, project_id, versions, cleanup_run_id=cleanup_run_id)
    _purge_project_leftovers(session, project_id)
    _delete_unused_project_tags(session, project_id)
    return counts


def _purge_version_group(session: Session, project_id: UUID, versions: list[DocumentVersion], *, cleanup_run_id: UUID) -> dict[str, int]:
    """ARCHBATCH609-001: the database rows of one group of unfinished versions, and their documents once no version is
    left. Large tables are changed at most ARCHIVE_ROW_BATCH rows per statement."""
    executions = _assert_archive_cleanup_safe(session, project_id, versions, cleanup_run_id=cleanup_run_id)
    version_ids = [version.id for version in versions]
    document_ids = sorted({version.document_id for version in versions})
    if not version_ids:
        return {"versions": 0, "documents": 0}

    pipeline_ids = list(session.scalars(select(PipelineRun.id).where(PipelineRun.project_id == project_id, PipelineRun.document_version_id.in_(version_ids))))
    validation_ids = list(session.scalars(select(ValidationRun.id).where(ValidationRun.project_id == project_id, ValidationRun.document_version_id.in_(version_ids))))
    sync_ids = list(session.scalars(select(DataSyncRun.id).join(DataConnection, DataConnection.id == DataSyncRun.data_connection_id)
                                    .where(DataConnection.project_id == project_id, DataSyncRun.document_version_id.in_(version_ids))))
    chat_ids = select(ChatRecord.id).where(ChatRecord.document_version_id.in_(version_ids))
    scan_ids = list(session.scalars(select(FileScanRun.id).where(FileScanRun.document_version_id.in_(version_ids))))
    _delete_unfinished_outbox_events(session, version_ids=version_ids, scan_ids=scan_ids)
    # Paid-call identity/accounting is independent of the removable content FK.
    _batched(session, OCRDocumentReceipt, and_(OCRDocumentReceipt.project_id == project_id, OCRDocumentReceipt.document_version_id.in_(version_ids)),
             {"document_id": None, "document_version_id": None, "run_id": None, "step_id": None,
              "content_removed_at": datetime.now(UTC), "content_cleanup_run_id": cleanup_run_id})
    execution_ids = [e.id for e in executions]
    if execution_ids:
        _batched(session, FileProcessingTask, FileProcessingTask.execution_id.in_(execution_ids))
        session.execute(delete(FileProcessingExecution).where(FileProcessingExecution.id.in_(execution_ids),
            FileProcessingExecution.parent_id.is_not(None)))
        session.execute(delete(FileProcessingExecution).where(FileProcessingExecution.id.in_(execution_ids)))
    _batched(session, AIModelUsageEvent, or_(AIModelUsageEvent.document_version_id.in_(version_ids), AIModelUsageEvent.chat_record_id.in_(chat_ids)), _USAGE_LINKS_CLEARED)
    _delete_runs(session, validation_ids=validation_ids)
    _batched(session, ValidationRunItem, ValidationRunItem.chat_record_id.in_(chat_ids), {"chat_record_id": None})
    _batched(session, ChatRecord, ChatRecord.document_version_id.in_(version_ids))
    _batched(session, DocumentReferenceEvent, or_(DocumentReferenceEvent.old_source_version_id.in_(version_ids), DocumentReferenceEvent.new_source_version_id.in_(version_ids)))
    source_reference_ids = list(session.scalars(select(DocumentReference.id).where(DocumentReference.source_version_id.in_(version_ids))))
    if source_reference_ids:
        _batched(session, DocumentReferenceEvent, DocumentReferenceEvent.reference_id.in_(source_reference_ids))
        session.execute(delete(DocumentReference).where(DocumentReference.id.in_(source_reference_ids)))
    _batched(session, ReviewRecord, ReviewRecord.document_version_id.in_(version_ids))
    retention_job_ids = select(StagingRetentionJob.id).where(StagingRetentionJob.document_version_id.in_(version_ids))
    _batched(session, OutboxEvent, and_(OutboxEvent.aggregate_type == "staging_retention_job", OutboxEvent.aggregate_id.in_(retention_job_ids)))
    session.execute(delete(StagingRetentionJob).where(StagingRetentionJob.document_version_id.in_(version_ids)))
    session.execute(update(ApprovalRequest).where(ApprovalRequest.document_version_id.in_(version_ids)).values(current_task_id=None))
    approval_validation_ids = list(session.scalars(select(ValidationRun.id).where(ValidationRun.approval_task_id.in_(
        select(ApprovalTask.id).where(ApprovalTask.document_version_id.in_(version_ids))))))
    _delete_runs(session, validation_ids=approval_validation_ids)
    session.execute(delete(ApprovalTask).where(ApprovalTask.document_version_id.in_(version_ids)))
    session.execute(delete(ApprovalRequest).where(ApprovalRequest.document_version_id.in_(version_ids)))
    session.execute(delete(GraphSyncJob).where(GraphSyncJob.document_version_id.in_(version_ids)))
    _delete_content_update_jobs(session, or_(DocumentContentUpdate.document_version_id.in_(version_ids),
        DocumentContentUpdate.source_version_id.in_(version_ids)))
    _delete_runs(session, pipeline_ids=pipeline_ids, sync_ids=sync_ids)
    session.execute(delete(ActiveVersionManifest).where(ActiveVersionManifest.document_version_id.in_(version_ids)))
    build_ids = select(EmbeddingBuild.id).where(EmbeddingBuild.document_version_id.in_(version_ids))
    _batched(session, EmbeddingBuildVector, EmbeddingBuildVector.embedding_build_id.in_(build_ids))
    session.execute(delete(EmbeddingBuild).where(EmbeddingBuild.document_version_id.in_(version_ids)))
    _batched(session, Chunk, Chunk.document_version_id.in_(version_ids))
    session.execute(delete(DocumentContentState).where(
        DocumentContentState.project_id == project_id,
        DocumentContentState.document_version_id.in_(version_ids)))
    session.execute(update(DocumentVersion).where(DocumentVersion.source_version_id.in_(version_ids)).values(source_version_id=None))
    # CHG-520 ARCH520-002: the four-station state has no cascade; it goes with its version.
    session.execute(delete(DocumentVersionStation).where(DocumentVersionStation.document_version_id.in_(version_ids)))
    session.execute(delete(DocumentVersion).where(DocumentVersion.id.in_(version_ids)))

    still_versioned = set(session.scalars(select(DocumentVersion.document_id).where(DocumentVersion.document_id.in_(document_ids)).distinct()))
    empty = [document_id for document_id in document_ids if document_id not in still_versioned]
    if empty:
        _delete_documents(session, empty)
    return {"versions": len(version_ids), "documents": len(empty)}


_USAGE_LINKS_CLEARED = {"document_version_id": None, "pipeline_run_id": None, "pipeline_step_id": None, "chat_record_id": None,
                        "validation_run_id": None, "validation_run_item_id": None}


def _delete_runs(session: Session, *, pipeline_ids: list[UUID] = (), validation_ids: list[UUID] = (), sync_ids: list[UUID] = ()) -> None:
    """Pipeline, validation and sync runs with their queued events, content update jobs and usage links."""
    if not (pipeline_ids or validation_ids or sync_ids):
        return
    pipeline_ids, validation_ids, sync_ids = list(pipeline_ids), list(validation_ids), list(sync_ids)
    _delete_unfinished_outbox_events(session, pipeline_ids=pipeline_ids, sync_ids=sync_ids, validation_ids=validation_ids)
    links = []
    if pipeline_ids:
        links += [AIModelUsageEvent.pipeline_run_id.in_(pipeline_ids),
                  AIModelUsageEvent.pipeline_step_id.in_(select(PipelineRunStep.id).where(PipelineRunStep.run_id.in_(pipeline_ids)))]
    if validation_ids:
        links += [AIModelUsageEvent.validation_run_id.in_(validation_ids),
                  AIModelUsageEvent.validation_run_item_id.in_(select(ValidationRunItem.id).where(ValidationRunItem.run_id.in_(validation_ids)))]
    if links:
        _batched(session, AIModelUsageEvent, or_(*links), _USAGE_LINKS_CLEARED)
    if validation_ids:
        session.execute(delete(ValidationRun).where(ValidationRun.id.in_(validation_ids)))
    if pipeline_ids:
        _delete_content_update_jobs(session, DocumentContentUpdate.pipeline_run_id.in_(pipeline_ids))
        session.execute(delete(PipelineRun).where(PipelineRun.id.in_(pipeline_ids)))
    if sync_ids:
        session.execute(delete(DataSyncRun).where(DataSyncRun.id.in_(sync_ids)))


def _delete_documents(session: Session, document_ids: list[UUID]) -> None:
    """Documents of the archived project that no longer have any version."""
    reference_ids = list(session.scalars(select(DocumentReference.id).where(or_(DocumentReference.target_document_id.in_(document_ids), DocumentReference.source_document_id.in_(document_ids)))))
    if reference_ids:
        _batched(session, DocumentReferenceEvent, DocumentReferenceEvent.reference_id.in_(reference_ids))
        session.execute(delete(DocumentReference).where(DocumentReference.id.in_(reference_ids)))
    pipeline_ids = list(session.scalars(select(PipelineRun.id).where(PipelineRun.document_id.in_(document_ids))))
    sync_ids = list(session.scalars(select(DataSyncRun.id).where(DataSyncRun.document_id.in_(document_ids))))
    _batched(session, AIModelUsageEvent, AIModelUsageEvent.document_id.in_(document_ids), {"document_id": None})
    _delete_runs(session, pipeline_ids=pipeline_ids, sync_ids=sync_ids)
    _delete_content_update_jobs(session, DocumentContentUpdate.document_id.in_(document_ids))
    # CHG-520 ARCH520-002: references from other documents become unresolved, as when a document is deleted.
    _batched(session, ChunkReference, ChunkReference.target_document_id.in_(document_ids),
             {"target_document_id": None, "status": "unresolved", "updated_at": datetime.now(UTC), "lock_version": ChunkReference.lock_version + 1})
    session.execute(update(DocumentVersion).where(DocumentVersion.source_document_id.in_(document_ids)).values(source_document_id=None))
    _batched(session, DocumentReferenceEvent, DocumentReferenceEvent.source_document_id.in_(document_ids))
    session.execute(delete(Document).where(Document.id.in_(document_ids)))


def _purge_project_leftovers(session: Session, project_id: UUID) -> None:
    """The project's runs that never completed but belong to no unfinished version (those went with their group)."""
    pending = (
        lambda: select(PipelineRun.id).where(PipelineRun.project_id == project_id, PipelineRun.status != "completed"),
        lambda: select(ValidationRun.id).where(ValidationRun.project_id == project_id, ValidationRun.status != "completed"),
        lambda: select(DataSyncRun.id).join(DataConnection, DataConnection.id == DataSyncRun.data_connection_id).where(
            DataConnection.project_id == project_id, DataSyncRun.status.not_in(("success", "unchanged"))),
    )
    for kind, query in zip(("pipeline_ids", "validation_ids", "sync_ids"), pending):
        while ids := list(session.scalars(query().limit(ARCHIVE_ROW_BATCH))):
            _delete_runs(session, **{kind: ids})


def _delete_unused_project_tags(session: Session, project_id: UUID) -> None:
    """ARCHBATCH609-003: only this project's tags are checked, each through the tag_id indexes."""
    used_by_chunk = select(1).where(ChunkTag.tag_id == Tag.id).exists()
    used_by_version = select(1).where(DocumentVersionTag.tag_id == Tag.id).exists()
    session.execute(delete(Tag).where(Tag.project_id == project_id, ~used_by_chunk, ~used_by_version))


def _delete_content_update_jobs(session: Session, where) -> None:
    """CHG-520 ARCH520-002: content update jobs of removed versions, with their queued events."""
    job_ids = list(session.scalars(select(DocumentContentUpdate.id).where(where)))
    if job_ids:
        session.execute(delete(OutboxEvent).where(OutboxEvent.aggregate_type == "document_content_update",
                                                  OutboxEvent.aggregate_id.in_(job_ids)))
        session.execute(delete(DocumentContentUpdate).where(DocumentContentUpdate.id.in_(job_ids)))


def _delete_unfinished_outbox_events(
    session: Session,
    *,
    version_ids: list[UUID] | None = None,
    pipeline_ids: list[UUID] | None = None,
    scan_ids: list[UUID] | None = None,
    sync_ids: list[UUID] | None = None,
    validation_ids: list[UUID] | None = None,
) -> None:
    aggregate_filters = []
    for aggregate_type, aggregate_ids in (
        ("document_version", version_ids),
        ("pipeline_run", pipeline_ids),
        ("file_scan_run", scan_ids),
        ("data_sync_run", sync_ids),
        ("validation_run", validation_ids),
    ):
        if aggregate_ids:
            aggregate_filters.append(
                (OutboxEvent.aggregate_type == aggregate_type) & OutboxEvent.aggregate_id.in_(aggregate_ids)
            )
    if aggregate_filters:
        session.execute(delete(OutboxEvent).where(or_(*aggregate_filters)))


def _fail_run(session: Session, run: ProjectArchiveRun, error_code: str) -> None:
    run.status = "failed"
    run.completed_at = datetime.now(UTC)
    run.heartbeat_at = run.completed_at
    run.lease_token = None
    run.lease_expires_at = None
    run.error_code = error_code
    run.error_message = "Project archive cleanup failed and can be retried"
