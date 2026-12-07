from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select, tuple_, update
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


def archive_impact(session: Session, project: Project) -> dict[str, int | str | UUID]:
    # ARCHIVE538-001: only the target project's versions are loaded; completed versions only by document id.
    completed = list(session.scalars(select(DocumentVersion.document_id).where(DocumentVersion.project_id == project.id, *completed_version_clause())))
    unfinished = _unfinished_versions(session, project.id)
    unfinished_ids = [version.id for version in unfinished]
    completed_document_ids = set(completed)
    unfinished_document_ids = {version.document_id for version in unfinished}
    return {
        "project_id": project.id,
        "project_name": project.name,
        "lock_version": project.lock_version,
        "completed_document_count": len(completed_document_ids),
        "completed_version_count": len(completed),
        "unfinished_version_count": len(unfinished),
        "unfinished_document_count": len(unfinished_document_ids),
        "deleted_document_count": len(unfinished_document_ids - completed_document_ids),
        "unfinished_file_count": len(_unfinished_object_targets(session, unfinished)),
        "unfinished_pipeline_count": len(_unfinished_pipeline_ids(session, project.id, unfinished_ids)),
        "unfinished_sync_count": len(_unfinished_sync_ids(session, project.id, unfinished_ids)),
        "unfinished_validation_count": len(_unfinished_validation_ids(session, project.id, unfinished_ids)),
        "unfinished_approval_count": _count_for_ids(session, ApprovalRequest, ApprovalRequest.document_version_id, unfinished_ids),
        "unfinished_staging_index_count": len({version.extraction_artifact_uri for version in unfinished if version.extraction_artifact_uri and version.extraction_artifact_uri.startswith("opensearch://")}),
        "unfinished_embedding_build_count": _count_for_ids(session, EmbeddingBuild, EmbeddingBuild.document_version_id, unfinished_ids),
        "unfinished_graph_count": _count_for_ids(session, GraphSyncJob, GraphSyncJob.document_version_id, unfinished_ids),
    }


def _count_for_ids(session: Session, model, column, ids: list[UUID]) -> int:
    if not ids:
        return 0
    return int(session.scalar(select(func.count()).select_from(model).where(column.in_(ids))) or 0)


def _unfinished_pipeline_ids(session: Session, project_id: UUID, version_ids: list[UUID]) -> list[UUID]:
    return list(
        session.scalars(
            select(PipelineRun.id).where(
                PipelineRun.project_id == project_id,
                or_(PipelineRun.document_version_id.in_(version_ids), PipelineRun.status != "completed"),
            )
        )
    )


def _unfinished_sync_ids(session: Session, project_id: UUID, version_ids: list[UUID]) -> list[UUID]:
    return list(
        session.scalars(
            select(DataSyncRun.id)
            .join(DataConnection, DataConnection.id == DataSyncRun.data_connection_id)
            .where(
                DataConnection.project_id == project_id,
                or_(DataSyncRun.document_version_id.in_(version_ids), DataSyncRun.status.not_in(("success", "unchanged"))),
            )
        )
    )


def _unfinished_validation_ids(session: Session, project_id: UUID, version_ids: list[UUID]) -> list[UUID]:
    return list(
        session.scalars(
            select(ValidationRun.id).where(
                ValidationRun.project_id == project_id,
                or_(ValidationRun.document_version_id.in_(version_ids), ValidationRun.status != "completed"),
            )
        )
    )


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
    run.status = "running"
    run.started_at = run.started_at or now
    run.heartbeat_at = now
    run.lease_token = token
    run.lease_expires_at = now + ARCHIVE_LEASE
    run.attempt += 1
    run.error_code = None
    run.error_message = None
    session.commit()

    unfinished_versions = _unfinished_versions(session, project.id)
    try:
        _assert_archive_cleanup_safe(session, project.id, unfinished_versions, cleanup_run_id=run_id)
        deleted_s3 = _delete_unfinished_s3_objects(settings, session, unfinished_versions)
        _renew_archive_lease(session, run_id, token)
        deleted_search = _delete_unfinished_search_artifacts(settings, unfinished_versions, session=session)
        _renew_archive_lease(session, run_id, token)
        deleted_graph = _delete_unfinished_graph_artifacts(settings, unfinished_versions)
        _renew_archive_lease(session, run_id, token)
        counts = _purge_unfinished_database_rows(session, project.id, unfinished_versions, cleanup_run_id=run_id)
        run = session.scalar(select(ProjectArchiveRun).where(ProjectArchiveRun.id == run_id).with_for_update())
        if run is None or run.status != "running" or run.lease_token != token:
            session.rollback()  # CHG-520 ARCH520-003: another worker owns the run now; its result stands.
            return
        run.status = "completed"
        run.completed_at = datetime.now(UTC)
        run.heartbeat_at = run.completed_at
        run.lease_token = None
        run.lease_expires_at = None
        run.deleted_version_count = counts["versions"]
        run.deleted_document_count = counts["documents"]
        run.deleted_s3_object_count = deleted_s3
        run.deleted_search_document_count = deleted_search
        run.deleted_graph_version_count = deleted_graph
        run.checkpoint = {**(run.checkpoint or {}), "completed": True}
        add_audit(session, actor_user_id=run.requested_by, action="project.archive.cleanup.completed", resource_type="project", resource_id=project.id, result="success", request_id=None, summary={"archive_run_id": str(run.id), **counts, "s3_objects": deleted_s3, "search_artifacts": deleted_search, "graph_versions": deleted_graph})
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
    return list(session.scalars(select(DocumentVersion).where(DocumentVersion.project_id == project_id, or_(DocumentVersion.published_at.is_(None), DocumentVersion.status.not_in(COMPLETED_VERSION_STATUSES)))))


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


def _uri_may_name(column, keys: list[str]):
    """SQL pre-filter: a URI that _s3_uri() parses to (bucket, key) starts with s3:// and contains the key text."""
    return and_(column.like("s3://%"), or_(*(func.strpos(column, key) > 0 for key in keys)))


def _retained_object_references(session: Session, unfinished_ids: list[UUID], candidates: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Which candidate objects any other version (any project) still references, by the same rules as _object_references.

    ARCHIVE538-001: instead of loading every other version in the system, each source is queried only for rows that can
    name a candidate; URI rows are confirmed with _s3_uri() so the result is the same as before.
    """
    if not candidates or not unfinished_ids:
        return set()
    found: set[tuple[str, str]] = set()

    def keep(pair) -> None:
        if pair in candidates:
            found.add(pair)

    def keep_uris(*uris) -> None:
        for uri in uris:
            keep(_s3_uri(uri))

    ordered = sorted(candidates)
    for start in range(0, len(ordered), _REFERENCE_BATCH):
        pairs = ordered[start:start + _REFERENCE_BATCH]
        keys = sorted({key for _, key in pairs})
        uri_columns = (DocumentVersion.original_snapshot_uri, DocumentVersion.markdown_artifact_uri, DocumentVersion.extraction_artifact_uri)
        for bucket, key, *uris in session.execute(
            select(DocumentVersion.storage_bucket, DocumentVersion.storage_key, *uri_columns).where(
                DocumentVersion.id.not_in(unfinished_ids),
                or_(tuple_(DocumentVersion.storage_bucket, DocumentVersion.storage_key).in_(pairs),
                    *(_uri_may_name(column, keys) for column in uri_columns)))):
            if bucket and key:
                keep((bucket, key))
            keep_uris(*uris)
        for row in session.execute(
            select(FileScanRun.quarantine_bucket, FileScanRun.quarantine_key, FileScanRun.accepted_bucket, FileScanRun.accepted_key).where(
                FileScanRun.document_version_id.is_not(None), FileScanRun.document_version_id.not_in(unfinished_ids),
                or_(tuple_(FileScanRun.quarantine_bucket, FileScanRun.quarantine_key).in_(pairs),
                    tuple_(FileScanRun.accepted_bucket, FileScanRun.accepted_key).in_(pairs)))):
            if row.quarantine_bucket and row.quarantine_key:
                keep((row.quarantine_bucket, row.quarantine_key))
            if row.accepted_bucket and row.accepted_key:
                keep((row.accepted_bucket, row.accepted_key))
        for input_ref, output_ref in session.execute(
            select(PipelineRunStep.input_artifact_ref, PipelineRunStep.output_artifact_ref)
            .join(PipelineRun, PipelineRun.id == PipelineRunStep.run_id)
            .where(PipelineRun.document_version_id.is_not(None), PipelineRun.document_version_id.not_in(unfinished_ids),
                   or_(_uri_may_name(PipelineRunStep.input_artifact_ref, keys), _uri_may_name(PipelineRunStep.output_artifact_ref, keys)))):
            keep_uris(input_ref, output_ref)
        for response_uri, output_uri in session.execute(
            select(OCRDocumentReceipt.response_artifact_uri, OCRDocumentReceipt.output_artifact_uri).where(
                OCRDocumentReceipt.document_version_id.is_not(None), OCRDocumentReceipt.document_version_id.not_in(unfinished_ids),
                OCRDocumentReceipt.content_removed_at.is_(None),
                or_(_uri_may_name(OCRDocumentReceipt.response_artifact_uri, keys), _uri_may_name(OCRDocumentReceipt.output_artifact_uri, keys)))):
            keep_uris(response_uri, output_uri)
    return found


def _unfinished_object_targets(session: Session, unfinished: list[DocumentVersion], retained: list[DocumentVersion] | None = None) -> set[tuple[str, str]]:
    """Objects of the unfinished versions that no other version references. `retained` names the other versions
    explicitly; by default every version outside `unfinished` counts, looked up per candidate object."""
    candidates = _object_references(session, unfinished)
    if retained is not None:
        return candidates - _object_references(session, retained)
    return candidates - _retained_object_references(session, [version.id for version in unfinished], candidates)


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
        retained_uris = set(session.scalars(select(DocumentVersion.extraction_artifact_uri).where(
            DocumentVersion.id.not_in([version.id for version in unfinished]),
            DocumentVersion.extraction_artifact_uri.in_({version.extraction_artifact_uri for version in candidates}))))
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
    executions = _assert_archive_cleanup_safe(session, project_id, versions, cleanup_run_id=cleanup_run_id)
    version_ids = [version.id for version in versions]
    document_ids = {version.document_id for version in versions}

    pipeline_ids = _unfinished_pipeline_ids(session, project_id, version_ids)
    pipeline_step_ids = list(session.scalars(select(PipelineRunStep.id).where(PipelineRunStep.run_id.in_(pipeline_ids)))) if pipeline_ids else []
    validation_ids = _unfinished_validation_ids(session, project_id, version_ids)
    validation_item_ids = list(session.scalars(select(ValidationRunItem.id).where(ValidationRunItem.run_id.in_(validation_ids)))) if validation_ids else []
    chat_ids = list(session.scalars(select(ChatRecord.id).where(ChatRecord.document_version_id.in_(version_ids))))
    scan_ids = list(session.scalars(select(FileScanRun.id).where(FileScanRun.document_version_id.in_(version_ids))))
    sync_ids = _unfinished_sync_ids(session, project_id, version_ids)
    _delete_unfinished_outbox_events(
        session,
        version_ids=version_ids,
        pipeline_ids=pipeline_ids,
        scan_ids=scan_ids,
        sync_ids=sync_ids,
        validation_ids=validation_ids,
    )
    # Paid-call identity/accounting is independent of the removable content FK.
    session.execute(update(OCRDocumentReceipt).where(OCRDocumentReceipt.project_id == project_id,
        OCRDocumentReceipt.document_version_id.in_(version_ids)).values(document_id=None,
        document_version_id=None, run_id=None, step_id=None, content_removed_at=datetime.now(UTC),
        content_cleanup_run_id=cleanup_run_id))
    execution_ids = [e.id for e in executions]
    if execution_ids:
        session.execute(delete(FileProcessingTask).where(FileProcessingTask.execution_id.in_(execution_ids)))
        session.execute(delete(FileProcessingExecution).where(FileProcessingExecution.id.in_(execution_ids),
            FileProcessingExecution.parent_id.is_not(None)))
        session.execute(delete(FileProcessingExecution).where(FileProcessingExecution.id.in_(execution_ids)))
    usage_filter = or_(
        AIModelUsageEvent.document_version_id.in_(version_ids),
        AIModelUsageEvent.pipeline_run_id.in_(pipeline_ids) if pipeline_ids else False,
        AIModelUsageEvent.pipeline_step_id.in_(pipeline_step_ids) if pipeline_step_ids else False,
        AIModelUsageEvent.validation_run_id.in_(validation_ids) if validation_ids else False,
        AIModelUsageEvent.validation_run_item_id.in_(validation_item_ids) if validation_item_ids else False,
        AIModelUsageEvent.chat_record_id.in_(chat_ids) if chat_ids else False,
    )
    session.execute(update(AIModelUsageEvent).where(usage_filter).values(document_version_id=None, pipeline_run_id=None, pipeline_step_id=None, chat_record_id=None, validation_run_id=None, validation_run_item_id=None))
    if validation_ids:
        session.execute(delete(ValidationRun).where(ValidationRun.id.in_(validation_ids)))
    if chat_ids:
        session.execute(update(ValidationRunItem).where(ValidationRunItem.chat_record_id.in_(chat_ids)).values(chat_record_id=None))
    session.execute(delete(ChatRecord).where(ChatRecord.document_version_id.in_(version_ids)))
    session.execute(delete(DocumentReferenceEvent).where(or_(DocumentReferenceEvent.old_source_version_id.in_(version_ids), DocumentReferenceEvent.new_source_version_id.in_(version_ids))))
    source_reference_ids = list(session.scalars(select(DocumentReference.id).where(DocumentReference.source_version_id.in_(version_ids))))
    if source_reference_ids:
        session.execute(delete(DocumentReferenceEvent).where(DocumentReferenceEvent.reference_id.in_(source_reference_ids)))
        session.execute(delete(DocumentReference).where(DocumentReference.id.in_(source_reference_ids)))
    session.execute(delete(ReviewRecord).where(ReviewRecord.document_version_id.in_(version_ids)))
    retention_job_ids = select(StagingRetentionJob.id).where(StagingRetentionJob.document_version_id.in_(version_ids))
    session.execute(delete(OutboxEvent).where(OutboxEvent.aggregate_type == "staging_retention_job",
        OutboxEvent.aggregate_id.in_(retention_job_ids)))
    session.execute(delete(StagingRetentionJob).where(StagingRetentionJob.document_version_id.in_(version_ids)))
    session.execute(update(ApprovalRequest).where(ApprovalRequest.document_version_id.in_(version_ids)).values(current_task_id=None))
    session.execute(delete(ValidationRun).where(ValidationRun.approval_task_id.in_(select(ApprovalTask.id).where(ApprovalTask.document_version_id.in_(version_ids)))))
    session.execute(delete(ApprovalTask).where(ApprovalTask.document_version_id.in_(version_ids)))
    session.execute(delete(ApprovalRequest).where(ApprovalRequest.document_version_id.in_(version_ids)))
    session.execute(delete(GraphSyncJob).where(GraphSyncJob.document_version_id.in_(version_ids)))
    _delete_content_update_jobs(session, or_(DocumentContentUpdate.document_version_id.in_(version_ids),
        DocumentContentUpdate.source_version_id.in_(version_ids),
        DocumentContentUpdate.pipeline_run_id.in_(pipeline_ids) if pipeline_ids else False))
    if pipeline_ids:
        session.execute(delete(PipelineRun).where(PipelineRun.id.in_(pipeline_ids)))
    if sync_ids:
        session.execute(delete(DataSyncRun).where(DataSyncRun.id.in_(sync_ids)))
    session.execute(delete(ActiveVersionManifest).where(ActiveVersionManifest.document_version_id.in_(version_ids)))
    build_ids = list(session.scalars(select(EmbeddingBuild.id).where(EmbeddingBuild.document_version_id.in_(version_ids))))
    if build_ids:
        session.execute(delete(EmbeddingBuildVector).where(EmbeddingBuildVector.embedding_build_id.in_(build_ids)))
    session.execute(delete(EmbeddingBuild).where(EmbeddingBuild.document_version_id.in_(version_ids)))
    session.execute(delete(Chunk).where(Chunk.document_version_id.in_(version_ids)))
    session.execute(delete(DocumentContentState).where(
        DocumentContentState.project_id == project_id,
        DocumentContentState.document_version_id.in_(version_ids)))
    session.execute(update(DocumentVersion).where(DocumentVersion.source_version_id.in_(version_ids)).values(source_version_id=None))
    # CHG-520 ARCH520-002: the four-station state has no cascade; it goes with its version.
    session.execute(delete(DocumentVersionStation).where(DocumentVersionStation.document_version_id.in_(version_ids)))
    session.execute(delete(DocumentVersion).where(DocumentVersion.id.in_(version_ids)))

    deleted_documents = 0
    for document_id in document_ids:
        remains = int(session.scalar(select(func.count()).select_from(DocumentVersion).where(DocumentVersion.document_id == document_id)) or 0)
        if remains == 0:
            reference_ids = list(session.scalars(select(DocumentReference.id).where(or_(DocumentReference.target_document_id == document_id, DocumentReference.source_document_id == document_id))))
            if reference_ids:
                session.execute(delete(DocumentReferenceEvent).where(DocumentReferenceEvent.reference_id.in_(reference_ids)))
                session.execute(delete(DocumentReference).where(DocumentReference.id.in_(reference_ids)))
            document_pipeline_ids = list(session.scalars(select(PipelineRun.id).where(PipelineRun.document_id == document_id)))
            document_pipeline_step_ids = list(session.scalars(select(PipelineRunStep.id).where(PipelineRunStep.run_id.in_(document_pipeline_ids)))) if document_pipeline_ids else []
            document_sync_ids = list(session.scalars(select(DataSyncRun.id).where(DataSyncRun.document_id == document_id)))
            _delete_unfinished_outbox_events(session, pipeline_ids=document_pipeline_ids, sync_ids=document_sync_ids)
            session.execute(
                update(AIModelUsageEvent)
                .where(
                    or_(
                        AIModelUsageEvent.document_id == document_id,
                        AIModelUsageEvent.pipeline_run_id.in_(document_pipeline_ids) if document_pipeline_ids else False,
                        AIModelUsageEvent.pipeline_step_id.in_(document_pipeline_step_ids) if document_pipeline_step_ids else False,
                    )
                )
                .values(document_id=None, pipeline_run_id=None, pipeline_step_id=None)
            )
            session.execute(delete(DataSyncRun).where(DataSyncRun.document_id == document_id))
            _delete_content_update_jobs(session, DocumentContentUpdate.document_id == document_id)
            session.execute(delete(PipelineRun).where(PipelineRun.document_id == document_id))
            # CHG-520 ARCH520-002: references from other documents become unresolved, as when a document is deleted.
            session.execute(update(ChunkReference).where(ChunkReference.target_document_id == document_id)
                            .values(target_document_id=None, status="unresolved", updated_at=datetime.now(UTC),
                                    lock_version=ChunkReference.lock_version + 1))
            session.execute(update(DocumentVersion).where(DocumentVersion.source_document_id == document_id).values(source_document_id=None))
            session.execute(delete(DocumentReferenceEvent).where(DocumentReferenceEvent.source_document_id == document_id))
            session.execute(delete(Document).where(Document.id == document_id))
            deleted_documents += 1
    used_tag_ids = select(ChunkTag.tag_id).union(select(DocumentVersionTag.tag_id))
    session.execute(delete(Tag).where(Tag.project_id == project_id, ~Tag.id.in_(used_tag_ids)))
    return {"versions": len(version_ids), "documents": deleted_documents}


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
