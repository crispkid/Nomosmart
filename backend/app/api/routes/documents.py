from __future__ import annotations

from dataclasses import dataclass

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Any
from pathlib import PurePath
from time import perf_counter
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy import delete, desc, exists, func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, defer
from app.domain.chunk_overlaps import chunk_overlaps
from app.domain.document_version_artifacts import full_strategy
from app.domain.stations import confirm_station, create_station_revision, paused_station, reopen_station, reuse_summary, station_rows, uses_stations
from app.domain.chunk_references import extract_version_references, reference_summary, release_deleted_target, resolve_pending_for
from app.domain.document_names import ensure_title_available, validate_title
from app.domain.tag_store import get_or_create_project_tag

from app.domain.project_access import get_scoped_project as _get_scoped_project, project_capabilities
from app.api.schemas import ApprovalChatEvidence, ApprovalChunkEvidence, ApprovalRequestResponse, ChunkEditPayload, DocumentReferenceSourceSummary, DocumentReextractPayload, DocumentReextractResponse, DocumentServiceSourceSummary, DocumentCounts, DocumentSummary, DocumentSummaryPage, DocumentDuplicateCheckPayload, DocumentDuplicateCheckResponse, DocumentDuplicateMatch, DocumentUpdateResponse, DocumentUploadResponse, DocumentUploadResult, KnowledgeAutoTagPayload, KnowledgeDetailResponse, KnowledgeTagCreatePayload, KnowledgeTagResponse, DocumentRenamePayload, ExtractionStationState, LifecycleImpactResponse, LifecycleUpdatePayload, ManualChunkCreatePayload, OriginalFileViewerMetadata, PipelineRunDetail, PipelineStepSummary, PipelineSummary, ProcessingDebugChunk, ProcessingDebugNode, ProcessingDebugResponse, RetryPipelineStepPayload, StartExtractionPayload, StartExtractionResponse, StationConfirmPayload, SubmissionEvidenceResponse, SubmitReviewPayload, ReviewRoutePerson, ReviewRouteResponse
from app.core.config import get_settings
from app.core.cursor import cursor_filter_hash, decode_cursor, encode_cursor
from app.core.errors import AppError
from app.api.document_responses import original_file_metadata, version_summary as _version_summary
from app.domain.queued_extraction import cancel_queued_extractions, hidden_cancelled_run
from app.db.models import ActiveVersionManifest, ApprovalRequest, ChatRecord, Chunk, ChunkTag, DataConnection, Document, DocumentReference, DocumentReferenceEvent, DocumentVersion, DocumentVersionTag, PipelineRun, PipelineRunStep, Project, Tag, ValidationRun
from app.db.session import get_db, get_session_factory
from app.domain.tag_details import chunk_tag_details_map as _chunk_tag_details_map, document_tag_details as _document_tag_details
from app.domain.ai_provider import generate_knowledge_tags
from app.domain.chat_citations import compact_citation_view, hydrate_citation_groups
from app.domain.chunk_artifacts import chunk_artifact_state, lock_chunk_write_scope, queue_chunk_artifact_reconciliation
from app.domain.document_content_updates import (can_edit_content, scoped_content, current_content, editor_source, content_edit_mode,
    queue_content_update, scoped_update, job_response, retry_content_update, cancel_failed_update, effective_pipeline)
from app.api.schemas import ContentUpdatePayload, ContentRetryPayload, ContentCancelPayload
from app.db.models import DocumentContentUpdate, User
from app.domain.chunk_representations import build_manual_chunk_representation
from app.domain.chunk_deletion import delete_candidate_chunk, reference_conflict
from app.domain.document_imports import UploadedFilePayload, create_reextraction_revision, create_updated_file_version, create_uploaded_document, start_document_extraction
from app.domain.document_list import DocumentListPosition, DocumentSort, DocumentState, document_counts, document_rows, selected_document_rows
from app.domain.document_layout import project_document_layout as _document_layout
from app.domain.document_summary import document_summary_metadata
from app.domain.document_execution import execution_projection
from app.domain.extraction_pipeline import retry_failed_step
from app.domain.markdown_artifacts import normalize_source_mappings, resolve_manual_source_mapping, resolve_markdown_artifact
from app.domain.markdown_structure import MarkdownStructureParser
from app.domain.multipart_upload import MultipartPayload
from app.domain.upload_stream import receive_upload
from app.domain.system_parameter_store import intake_settings
from app.domain.staging_retention import retention_state
from app.domain.upload_content import UploadContent
from app.domain.public_api_controls import begin_idempotent_operation, complete_idempotent_operation, require_idempotency_key
from app.domain.model_usage import record_model_usage
from app.domain.reference_events import create_source_reference_events
from app.domain.review_publish import resolve_review_route, submit_review
from app.domain.submission_evidence import build_submission_evidence
from app.domain.system_prompts import resolve_system_prompt
from app.integrations.provider_http import provider_retry, retry_policy_for
from app.integrations.s3_storage import S3ObjectStorage
from app.security.context import IdentityContext, get_identity_context
from app.security.project_roles import has_project_operation, require_project_operation
from app.services.audit import add_audit


router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])


@router.get("/{document_id}/versions/{version_id}/content-editor")
def get_content_editor(project_id: UUID, document_id: UUID, version_id: UUID, request: Request,
    chunk_id: UUID | None = None, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)):
    project, document, version = scoped_content(session,project_id,document_id,version_id,context)
    result = editor_source(session,project,document,version,context,request.app.state.settings,chunk_id)
    result["original_file"] = _original_file_metadata(project.id,document.id,version,document.title).model_dump(mode="json")
    return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


@router.post("/{document_id}/versions/{version_id}/content-updates")
async def save_document_content(project_id: UUID, document_id: UUID, version_id: UUID, request: Request,
    idempotency_key: str | None = Header(default=None,alias="Idempotency-Key"),
    context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)):
    # Bound before JSON decoding; escaped Unicode can expand UTF-8 text sixfold.
    settings = request.app.state.settings
    await run_in_threadpool(_authorize_content_edit,session,project_id,document_id,version_id,context)
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > settings.content_edit_max_utf8_bytes * 6 + 65536:
            raise AppError("content_edit_too_large","Content request exceeds the configured limit",status_code=413)
        body.extend(part)
    try:
        payload = ContentUpdatePayload.model_validate_json(bytes(body))
    except ValueError as exc:
        raise AppError("content_edit_invalid","Content request is invalid",status_code=422) from exc
    body_json,code = await run_in_threadpool(_queue_content_edit,session,settings,request.state.request_id,project_id,document_id,version_id,
        idempotency_key,payload,context)
    return JSONResponse(body_json,status_code=code)


def _authorize_content_edit(session: Session,project_id: UUID,document_id: UUID,version_id: UUID,context: IdentityContext) -> None:
    project,_,_ = scoped_content(session,project_id,document_id,version_id,context)
    if not can_edit_content(session,project.id,context.user_id):
        raise AppError("project_editor_required","Editor permission is required",status_code=403)
    # Release the connection while the client streams the request body.
    session.commit()


def _queue_content_edit(session: Session,settings,request_id: str,project_id: UUID,document_id: UUID,version_id: UUID,
    idempotency_key: str | None,payload: ContentUpdatePayload,context: IdentityContext):
    project,document,version = scoped_content(session,project_id,document_id,version_id,context,write=True)
    replay,record = begin_idempotent_operation(session,settings,scope=f"content-edit:{project.id}:{document.id}:{context.user_id}",
        raw_key=idempotency_key,request_payload={"version_id":str(version.id),"payload":payload.model_dump(mode="json")})
    if replay:
        return replay.body,replay.status_code
    result = queue_content_update(session,project,document,version,payload,context.user_id,settings,request_id)
    code = 202 if result["changed"] else 200
    complete_idempotent_operation(record,result,status_code=code)
    session.commit()
    return result,code


@router.get("/{document_id}/versions/{version_id}/content-updates/{update_id}")
def get_content_update(project_id: UUID,document_id: UUID,version_id: UUID,update_id: UUID,
    context: IdentityContext = Depends(get_identity_context),session: Session = Depends(get_db)):
    project,document,version = scoped_content(session,project_id,document_id,version_id,context)
    return job_response(scoped_update(session,project,document,version,update_id))


@router.post("/{document_id}/versions/{version_id}/content-updates/{update_id}/retry")
def retry_document_content(project_id: UUID,document_id: UUID,version_id: UUID,update_id: UUID,payload: ContentRetryPayload,
    request: Request,idempotency_key: str | None = Header(default=None,alias="Idempotency-Key"),
    context: IdentityContext = Depends(get_identity_context),session: Session = Depends(get_db)):
    project,document,version = scoped_content(session,project_id,document_id,version_id,context,write=True)
    job = scoped_update(session,project,document,version,update_id)
    replay,record = begin_idempotent_operation(session,request.app.state.settings,
        scope=f"content-retry:{project.id}:{job.id}:{context.user_id}",raw_key=idempotency_key,
        request_payload={"update_id":str(job.id),"lock_version":payload.lock_version})
    if replay:
        return JSONResponse(replay.body,status_code=replay.status_code)
    result = retry_content_update(session,project,version,job,payload.lock_version)
    complete_idempotent_operation(record,result,status_code=202)
    add_audit(session,actor_user_id=context.user_id,action="document.content_update.retry",resource_type="document_version",resource_id=version.id,
        result="success",request_id=request.state.request_id,summary={"update_id":str(job.id),"revision":job.target_revision})
    session.commit()
    return JSONResponse(result,status_code=202)

@router.post("/{document_id}/versions/{version_id}/content-updates/{update_id}/cancel")
def cancel_document_content(project_id: UUID, document_id: UUID, version_id: UUID, update_id: UUID,
    payload: ContentCancelPayload, request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)):
    project, document, version = scoped_content(session, project_id, document_id, version_id, context, write=True)
    job = scoped_update(session, project, document, version, update_id)
    replay, record = begin_idempotent_operation(session, request.app.state.settings,
        scope=f"content-cancel:{project.id}:{job.id}:{context.user_id}", raw_key=idempotency_key,
        request_payload={"update_id":str(job.id), "payload":payload.model_dump(mode="json")})
    if replay:
        return JSONResponse(replay.body, status_code=replay.status_code)
    result = cancel_failed_update(session, project, document, version, job, payload, context.user_id, request.state.request_id)
    complete_idempotent_operation(record, result, status_code=200)
    session.commit()
    return JSONResponse(result)


REVIEW_LOCKED_VERSION_STATUSES = {"pending_manager_review", "pending_owner_review", "approved"}


class _CompensatingStorage:
    def __init__(self, storage: S3ObjectStorage) -> None:
        self._storage = storage
        self._created: list[tuple[str, str]] = []
        self._uncertain_write = False
        self.commit_started = False

    def put_object(self, *, bucket: str, key: str, body: bytes | UploadContent, content_type: str | None):
        # Track the actual isolated key before PUT, including uncertain writes.
        prefix = self._storage.object_prefix
        if prefix and not key.startswith(prefix):
            key = prefix + key.lstrip("/")
        self._created.append((bucket, key))
        try:
            return self._storage.put_object(bucket=bucket, key=key, body=body, content_type=content_type)
        except Exception:
            # A remote in-flight PUT may complete after DELETE/HEAD. Retain explicit
            # cleanup-failed evidence rather than claiming an absent HEAD is proof.
            self._uncertain_write = True
            raise

    def compensate(self) -> bool:
        if self.commit_started and self._created:
            # COMMIT response loss is not proof of rollback. Never delete a source
            # that may already belong to a committed version/idempotency result.
            return False
        complete = not self._uncertain_write
        for bucket, key in reversed(self._created):
            try:
                self._storage.delete_object(bucket=bucket, key=key)
                try:
                    self._storage.object_status(bucket=bucket, key=key)
                except AppError as exc:
                    if exc.code != "s3_object_missing":
                        complete = False
                else:
                    complete = False
            except Exception:
                complete = False
        return complete


def _process_upload_item(
    *,
    session_factory,
    settings,
    project_id: UUID,
    actor_user_id: UUID,
    visible_project_ids: set[UUID],
    request_id: str,
    raw_key: str,
    index: int,
    file: UploadedFilePayload,
    requested_ocr_id: UUID | None,
    force_ocr: bool,
    start_extraction: bool,
) -> DocumentUploadResult:
    item_payload = {
        "index": index,
        "filename": file.filename,
        "content_type": file.content_type,
        "sha256": file.source.sha256,
        "ocr_model_id": str(requested_ocr_id) if requested_ocr_id else None,
        "force_ocr": force_ocr,
    }
    storage = _CompensatingStorage(S3ObjectStorage(settings))
    try:
        with session_factory() as item_session:
            project = item_session.get(Project, project_id)
            if project is None or project.status != "active":
                raise AppError("project_archived", "Archived projects cannot accept uploads", status_code=409)
            require_project_operation(item_session, project.id, actor_user_id, visible_project_ids, "upload", code="project_editor_required", message="Owner or Editor role is required for document import")
            replay, item_record = begin_idempotent_operation(
                item_session,
                settings,
                scope=f"document-upload-item:{project.id}:{actor_user_id}:{index}",
                raw_key=raw_key,
                request_payload=item_payload,
            )
            if replay is not None:
                return DocumentUploadResult.model_validate(replay.body)
            document, version, pipeline = create_uploaded_document(
                session=item_session,
                settings=settings,
                storage=storage,
                project=project,
                actor_user_id=actor_user_id,
                file=file,
                requested_ocr_model_id=requested_ocr_id,
                force_ocr=force_ocr,
                start_extraction=start_extraction,
                visible_project_ids=set(visible_project_ids),
            )
            item_session.flush()
            result = DocumentUploadResult(
                index=index,
                filename=file.filename,
                status="success",
                document=_project_document(item_session, document, version, pipeline, visible_project_ids=visible_project_ids, capabilities=project_capabilities(item_session, project, user_id=actor_user_id, visible_project_ids=visible_project_ids)),
                started_extraction=pipeline is not None,
            )
            complete_idempotent_operation(item_record, result.model_dump(mode="json"))
            add_audit(
                item_session,
                actor_user_id=actor_user_id,
                action="document.upload.item",
                resource_type="document",
                resource_id=document.id,
                result="success",
                request_id=request_id,
                summary={"index": index, "filename_hash": hashlib.sha256(file.filename.encode("utf-8")).hexdigest()},
            )
            storage.commit_started = True
            item_session.commit()
            return result
    except AppError as exc:
        compensation_complete = storage.compensate()
        result = DocumentUploadResult(
            index=index,
            filename=file.filename,
            status="failed",
            error_code=exc.code if compensation_complete else "upload_compensation_failed",
            message=exc.message if compensation_complete else "Upload failed and object-store cleanup requires operator reconciliation",
            error_details=exc.details if compensation_complete and exc.code == "document_title_duplicate" else None,
        )
    except Exception:
        compensation_complete = storage.compensate()
        result = DocumentUploadResult(
            index=index,
            filename=file.filename,
            status="failed",
            error_code="upload_failed" if compensation_complete else "upload_compensation_failed",
            message="Upload failed" if compensation_complete else "Upload failed and object-store cleanup requires operator reconciliation",
        )

    with session_factory() as evidence_session:
        replay, item_record = begin_idempotent_operation(
            evidence_session,
            settings,
            scope=f"document-upload-item:{project_id}:{actor_user_id}:{index}",
            raw_key=raw_key,
            request_payload=item_payload,
        )
        if replay is not None:
            return DocumentUploadResult.model_validate(replay.body)
        complete_idempotent_operation(item_record, result.model_dump(mode="json"))
        add_audit(
            evidence_session,
            actor_user_id=actor_user_id,
            action="document.upload.item",
            resource_type="project",
            resource_id=project_id,
            result="failed",
            request_id=request_id,
            summary={"index": index, "error_code": result.error_code},
        )
        evidence_session.commit()
    return result


FULL_LIST_MAX = 1000  # CHG-629 DOCCAP629-001
SELECTED_DOCUMENTS_MAX = 200


@router.get("", response_model=list[DocumentSummary])
def list_project_documents(project_id: UUID, request: Request, response: Response, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> list[DocumentSummary]:
    """The newest FULL_LIST_MAX documents; when there are more, `X-Next-Cursor` continues at `/documents/page`."""
    project = _get_scoped_project(session, project_id, context)
    rows = document_rows(session, project.id, limit=FULL_LIST_MAX + 1)
    if len(rows) > FULL_LIST_MAX:
        rows = rows[:FULL_LIST_MAX]
        response.headers["X-Next-Cursor"] = _document_cursor(request.app.state.settings, project.id, rows[-1][0], None, None, "updated_at")
    return _document_summaries(session, project, context, rows)


@router.get("/page", response_model=DocumentSummaryPage)
def list_project_documents_page(
    project_id: UUID,
    request: Request,
    cursor: str | None = Query(default=None, max_length=4096),
    limit: int = Query(default=50, ge=1, le=200),
    q: Annotated[str | None, Query(max_length=200)] = None,
    state: DocumentState | None = None,
    sort: DocumentSort | None = None,
    document_id: Annotated[list[UUID] | None, Query(max_length=SELECTED_DOCUMENTS_MAX)] = None,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> DocumentSummaryPage:
    """Cursor-paged document list, by default in the order of the full list (OPT424-016, D424-10), with name search,
    state filter and order (CHG-629 DOCPAGE629-001), or the named documents only (DOCPAGE629-002)."""
    project = _get_scoped_project(session, project_id, context)
    query = (q or "").strip() or None
    if document_id:
        if cursor or query or state or sort:
            raise AppError("document_list_filter_conflict", "document_id cannot be combined with cursor, q, state or sort", status_code=422)
        return DocumentSummaryPage(items=_document_summaries(session, project, context, selected_document_rows(session, project.id, document_id)))
    settings = request.app.state.settings
    order: DocumentSort = sort or "updated_at"
    after = None
    if cursor:
        payload = decode_cursor(settings, namespace="documents", value=cursor)
        try:
            if payload.get("project") != str(project.id) or payload.get("filter") != _document_list_filter(query, state, order):
                raise ValueError("cursor_scope_mismatch")
            after = DocumentListPosition(datetime.fromisoformat(str(payload["updated_at"])), str(payload["title"]), UUID(str(payload["id"])))
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
    rows = document_rows(session, project.id, query=query, state=state, sort=order, after=after, limit=limit + 1)
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = _document_cursor(settings, project.id, rows[-1][0], query, state, order)
    return DocumentSummaryPage(items=_document_summaries(session, project, context, rows), next_cursor=next_cursor)


@router.get("/summary", response_model=DocumentCounts)
def get_project_document_counts(project_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> DocumentCounts:
    project = _get_scoped_project(session, project_id, context)
    return DocumentCounts(**document_counts(session, project.id))


def _document_list_filter(query: str | None, state: str | None, sort: str) -> str | None:
    """What a cursor belongs to besides the project; the plain list keeps the cursors of earlier versions."""
    return None if (query, state, sort) == (None, None, "updated_at") else cursor_filter_hash([query, state, sort])


def _document_cursor(settings, project_id: UUID, last: Document, query: str | None, state: str | None, sort: str) -> str:
    payload = {"project": str(project_id), "updated_at": last.updated_at.isoformat(), "title": last.title, "id": str(last.id)}
    scope = _document_list_filter(query, state, sort)
    return encode_cursor(settings, namespace="documents", payload=payload if scope is None else {**payload, "filter": scope})


def _document_summaries(session: Session, project, context: IdentityContext, rows) -> list[DocumentSummary]:
    capabilities = project_capabilities(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids))
    document_ids = [document.id for document, _version, _pipeline in rows]
    prefetched = _prefetch_document_list(session, project.id, document_ids)
    # CHG-524 QBATCH524-002: the summary metadata reuses the versions and documents already read for the list.
    metadata = document_summary_metadata(session, project.id, document_ids,
                                         versions=[version for versions in prefetched.versions.values() for version in versions],
                                         documents=[document for document, _version, _pipeline in rows])
    visible = set(context.visible_project_ids)
    return [_project_document(session, document, version, pipeline, visible_project_ids=visible, capabilities=capabilities, summary_metadata=metadata, prefetched=prefetched) for document, version, pipeline in rows]


class _ReferenceSources:
    """Source rows behind the referenced and copied documents of a list, one query per table (CHG-524 QBATCH524-002)."""

    def __init__(self, session: Session, references: dict[UUID, DocumentReference], versions: dict[UUID, list[DocumentVersion]]):
        self.session = session
        copied = [version for items in versions.values() for version in items
                  if version.source_document_id is not None and version.source_version_id is not None and version.source_document_id != version.document_id]
        self.rows: dict[type, dict[UUID, Any]] = {}
        document_ids = {reference.source_document_id for reference in references.values()} | {version.source_document_id for version in copied}
        self._load(Document, document_ids)
        self._load(Project, {reference.source_project_id for reference in references.values()}
                   | {document.project_id for document in self.rows[Document].values()})
        self._load(DocumentVersion, {reference.source_version_id for reference in references.values()} | {version.source_version_id for version in copied})
        self.latest_active: dict[UUID, DocumentVersion] = {version.document_id: version for version in session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id.in_(document_ids), DocumentVersion.status == "active")
            .distinct(DocumentVersion.document_id)
            .order_by(DocumentVersion.document_id, desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision), desc(DocumentVersion.created_at))
        )} if document_ids else {}
        reference_ids = [reference.id for reference in references.values()]
        self.pending_events: dict[UUID, int] = dict(session.execute(
            select(DocumentReferenceEvent.reference_id, func.count())
            .where(DocumentReferenceEvent.reference_id.in_(reference_ids), DocumentReferenceEvent.resolved_at.is_(None))
            .group_by(DocumentReferenceEvent.reference_id)
        ).all()) if reference_ids else {}
        self.latest_event_at: dict[UUID, datetime] = dict(session.execute(
            select(DocumentReferenceEvent.reference_id, DocumentReferenceEvent.created_at)
            .where(DocumentReferenceEvent.reference_id.in_(reference_ids))
            .distinct(DocumentReferenceEvent.reference_id)
            .order_by(DocumentReferenceEvent.reference_id, desc(DocumentReferenceEvent.created_at))
        ).all()) if reference_ids else {}

    def _load(self, model, ids: set[UUID]) -> None:
        self.rows[model] = {row.id: row for row in self.session.scalars(select(model).where(model.id.in_(ids)))} if ids else {}

    def get(self, model, key: UUID):
        loaded = self.rows[model]
        return loaded[key] if key in loaded else self.session.get(model, key)


@dataclass(frozen=True)
class _DocumentListPrefetch:
    versions: dict[UUID, list[DocumentVersion]]
    connections: list[DataConnection]
    references: dict[UUID, DocumentReference]
    superseded: dict[UUID, list[tuple[UUID, str]]] | None = None
    sources: _ReferenceSources | None = None


def _prefetch_document_list(session: Session, project_id: UUID, document_ids: list[UUID]) -> _DocumentListPrefetch:
    """Load per-document relations once for the whole list (OPT424-016)."""
    versions: dict[UUID, list[DocumentVersion]] = {}
    references: dict[UUID, DocumentReference] = {}
    if document_ids:
        for version in session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id.in_(document_ids), DocumentVersion.project_id == project_id)
            .options(defer(DocumentVersion.chunk_strategy))  # CHG-575 PERF575-007
            .order_by(DocumentVersion.document_id, desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision), desc(DocumentVersion.created_at))
        ):
            versions.setdefault(version.document_id, []).append(version)
        references = {reference.target_document_id: reference for reference in session.scalars(
            select(DocumentReference)
            .where(DocumentReference.target_document_id.in_(document_ids), DocumentReference.status != "detached")
            .distinct(DocumentReference.target_document_id)
            .order_by(DocumentReference.target_document_id, desc(DocumentReference.updated_at), desc(DocumentReference.created_at))
        )}
    connections = list(session.scalars(select(DataConnection).where(DataConnection.project_id == project_id)))
    from app.domain.chunk_references import superseded_by_map
    return _DocumentListPrefetch(versions=versions, connections=connections, references=references,
                                 superseded=superseded_by_map(session, document_ids),
                                 sources=_ReferenceSources(session, references, versions))


@router.post("/duplicate-check", response_model=DocumentDuplicateCheckResponse)
def check_duplicate_documents(project_id: UUID, payload: DocumentDuplicateCheckPayload, context: IdentityContext = Depends(get_identity_context),
                              session: Session = Depends(get_db)) -> DocumentDuplicateCheckResponse:
    """CHG-497 DUP497-001: same-content versions in this project, for the people who may upload here (D497-05)."""
    project = _authorize_upload(session, project_id, context)
    rows = session.execute(
        select(DocumentVersion.content_sha256, Document.id, Document.title, DocumentVersion.id, DocumentVersion.version_label)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(Document.project_id == project.id, Document.is_deleted.is_(False), DocumentVersion.content_sha256.in_(set(payload.sha256)))
        .order_by(DocumentVersion.content_sha256, DocumentVersion.created_at.desc(), DocumentVersion.id.desc())
    ).all()
    newest: dict[str, DocumentDuplicateMatch] = {}
    for digest, document_id, title, version_id, label in rows:
        newest.setdefault(digest, DocumentDuplicateMatch(sha256=digest, document_id=document_id, title=title, version_id=version_id, version_label=label))
    return DocumentDuplicateCheckResponse(matches=[newest[digest] for digest in dict.fromkeys(payload.sha256) if digest in newest])


@router.post("/upload", response_model=DocumentUploadResponse, status_code=200)
async def upload_documents(
    project_id: UUID,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> DocumentUploadResponse:
    project = await run_in_threadpool(_authorize_upload, session, project_id, context)
    raw_key = require_idempotency_key(idempotency_key)
    request.state.upload_settings = await run_in_threadpool(_upload_settings_before_stream, session, request.app.state.settings)
    async with receive_upload(request, settings=request.state.upload_settings) as payload:
        return await run_in_threadpool(_complete_upload_documents, project, request, raw_key, context, session, payload)


def _upload_settings_before_stream(session: Session, settings):
    upload_settings = intake_settings(session, settings)
    # Streaming may take minutes; do not hold a connection or transaction open.
    session.commit()
    return upload_settings


def _authorize_upload(session: Session, project_id: UUID, context: IdentityContext) -> Project:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "upload", code="project_editor_required", message="Owner or Editor role is required for document import")
    return project


def _complete_upload_documents(project: Project, request: Request, raw_key: str, context: IdentityContext, session: Session, payload: MultipartPayload) -> DocumentUploadResponse:
    requested_ocr_id = _optional_uuid(payload.fields.get("ocr_model_id"))
    force_ocr = payload.fields.get("force_ocr", "false").lower() == "true"
    if not payload.files:
        raise AppError("upload_file_required", "At least one file is required", status_code=422)
    request_payload = {
        "project_id": str(project.id),
        "ocr_model_id": str(requested_ocr_id) if requested_ocr_id else None,
        "force_ocr": force_ocr,
        "files": [
            {"index": index, "filename": file.filename, "content_type": file.content_type, "sha256": file.source.sha256}
            for index, file in enumerate(payload.files)
        ],
    }
    replay, request_record = begin_idempotent_operation(
        session,
        request.app.state.settings,
        scope=f"document-upload:{project.id}:{context.user_id}",
        raw_key=raw_key,
        request_payload=request_payload,
    )
    if replay is not None:
        return DocumentUploadResponse.model_validate(replay.body)
    session.commit()

    session_factory = get_session_factory()
    results: list[DocumentUploadResult] = []
    start_extraction = len(payload.files) == 1
    for index, file in enumerate(payload.files):
        results.append(
            _process_upload_item(
                session_factory=session_factory,
                settings=request.state.upload_settings,
                project_id=project.id,
                actor_user_id=context.user_id,
                visible_project_ids=set(context.visible_project_ids),
                request_id=request.state.request_id,
                raw_key=raw_key,
                index=index,
                file=file,
                requested_ocr_id=requested_ocr_id,
                force_ocr=force_ocr,
                start_extraction=start_extraction,
            )
        )

    response = DocumentUploadResponse(
        request_id=request.state.request_id,
        success_count=sum(1 for item in results if item.status == "success"),
        failed_count=sum(1 for item in results if item.status == "failed"),
        results=results,
    )
    request_record = session.get(type(request_record), request_record.id)
    if request_record is None:
        raise AppError("idempotency_record_missing", "Upload idempotency record is unavailable", status_code=503)
    complete_idempotent_operation(request_record, response.model_dump(mode="json"))
    add_audit(session, actor_user_id=context.user_id, action="document.upload.batch", resource_type="project", resource_id=project.id, result="success", request_id=request.state.request_id, summary={"success_count": response.success_count, "failed_count": response.failed_count, "force_ocr": force_ocr})
    session.commit()
    return response


@router.post("/{document_id}/versions/update-file", response_model=DocumentUpdateResponse)
async def update_uploaded_document_file(
    project_id: UUID,
    document_id: UUID,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> DocumentUpdateResponse:
    project, document = await run_in_threadpool(_authorize_update_file, session, project_id, document_id, context)
    request.state.upload_settings = await run_in_threadpool(_upload_settings_before_stream, session, request.app.state.settings)
    async with receive_upload(request, settings=request.state.upload_settings) as payload:
        return await run_in_threadpool(_complete_update_file, project, document, request, context, session, payload)


def _authorize_update_file(session: Session, project_id: UUID, document_id: UUID, context: IdentityContext) -> tuple[Project, Document]:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "update_source", code="project_editor_required", message="Owner or Editor role is required for document update")
    document = session.get(Document, document_id)
    if document is None or document.project_id != project.id:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    return project, document


def _complete_update_file(project: Project, document: Document, request: Request, context: IdentityContext, session: Session, payload: MultipartPayload) -> DocumentUpdateResponse:
    if len(payload.files) != 1:
        raise AppError("single_update_file_required", "Exactly one replacement file is required", status_code=422)
    requested_ocr_id = _optional_uuid(payload.fields.get("ocr_model_id"))
    force_ocr = payload.fields.get("force_ocr", "false").lower() == "true"
    latest_before = session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == document.id).order_by(desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision), desc(DocumentVersion.created_at)).limit(1))
    storage = _CompensatingStorage(S3ObjectStorage(request.app.state.settings))
    try:
        version, pipeline, no_change = create_updated_file_version(
            session=session,
            settings=request.state.upload_settings,
            storage=storage,
            project=project,
            document=document,
            actor_user_id=context.user_id,
            file=payload.files[0],
            requested_ocr_model_id=requested_ocr_id,
            force_ocr=force_ocr,
        )
        if not no_change:
            create_source_reference_events(
                session,
                source_document=document,
                event_type="source_updated",
                old_source_version_id=latest_before.id if latest_before else None,
                new_source_version_id=version.id,
            )
        add_audit(
            session,
            actor_user_id=context.user_id,
            action="document.version.update_file",
            resource_type="document",
            resource_id=document.id,
            result="success",
            request_id=request.state.request_id,
            summary={"version_id": str(version.id), "no_change": no_change},
        )
        storage.commit_started = True
        session.commit()
    except Exception as exc:
        session.rollback()
        if not storage.compensate():
            raise AppError(
                "upload_compensation_failed",
                "Replacement upload failed and stored object cleanup did not complete",
                status_code=503,
            ) from exc
        raise
    session.refresh(document)
    session.refresh(version)
    if pipeline is not None:
        session.refresh(pipeline)
    message = "No content change detected; no new version was created." if no_change else "Replacement file accepted and extraction started."
    return DocumentUpdateResponse(
        document=_project_document(session, document, version, pipeline, visible_project_ids=set(context.visible_project_ids), capabilities=project_capabilities(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids))),
        latest_pipeline=_pipeline_summary(pipeline) if pipeline else None,
        no_change=no_change,
        message=message,
    )


@router.post("/{document_id}/re-extract", response_model=DocumentReextractResponse, status_code=201)
def reextract_document(
    project_id: UUID,
    document_id: UUID,
    payload: DocumentReextractPayload,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> DocumentReextractResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "extract", code="project_editor_required", message="Owner or Editor role is required to re-extract a document")
    replay, record = begin_idempotent_operation(
        session,
        request.app.state.settings,
        scope=f"document-reextract:{project.id}:{document_id}:{context.user_id}",
        raw_key=idempotency_key,
        request_payload={"document_id": str(document_id), "payload": payload.model_dump(mode="json")},
    )
    if replay is not None:
        return DocumentReextractResponse.model_validate(replay.body)
    document, version, pipeline = create_reextraction_revision(
        session=session,
        settings=intake_settings(session, request.app.state.settings),
        project=project,
        document_id=document_id,
        source_version_id=payload.source_version_id,
        source_content_sha256=payload.source_content_sha256,
        document_lock_version=payload.lock_version,
        actor_user_id=context.user_id,
        requested_ocr_model_id=payload.ocr_model_id,
        force_ocr=payload.force_ocr,
    )
    response = DocumentReextractResponse(
        document_id=document.id,
        source_version_id=payload.source_version_id,
        document_version_id=version.id,
        version_label=version.version_label,
        pipeline_run_id=pipeline.id,
        status=pipeline.status,
    )
    complete_idempotent_operation(record, response.model_dump(mode="json"), status_code=201)
    add_audit(
        session,
        actor_user_id=context.user_id,
        action="document.reextract.queued",
        resource_type="document_version",
        resource_id=version.id,
        result="success",
        request_id=request.state.request_id,
        summary={"source_version_id": str(payload.source_version_id), "pipeline_run_id": str(pipeline.id)},
    )
    session.commit()
    return response


@router.post("/{document_id}/versions/{version_id}/extract", response_model=StartExtractionResponse)
def start_extraction(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    payload: StartExtractionPayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> StartExtractionResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "extract", code="project_editor_required", message="Owner or Editor role is required to start extraction")
    document = session.get(Document, document_id)
    version = session.get(DocumentVersion, version_id)
    if document is None or version is None or document.project_id != project.id or version.document_id != document.id:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    _ensure_not_review_locked(version, "document.extraction.start")
    pipeline = start_document_extraction(session=session, settings=intake_settings(session, request.app.state.settings), project=project, document=document, version=version, actor_user_id=context.user_id, requested_ocr_model_id=payload.ocr_model_id, force_ocr=payload.force_ocr)
    add_audit(session, actor_user_id=context.user_id, action="document.extraction.start", resource_type="document", resource_id=document.id, result="success", request_id=request.state.request_id, summary={"version_id": str(version.id), "force_ocr": payload.force_ocr})
    session.commit()
    session.refresh(document)
    session.refresh(version)
    session.refresh(pipeline)
    return StartExtractionResponse(document=_project_document(session, document, version, pipeline, visible_project_ids=set(context.visible_project_ids), capabilities=project_capabilities(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids))), pipeline=_pipeline_summary(pipeline))


@router.post("/{document_id}/versions/{version_id}/submit-review", response_model=ApprovalRequestResponse, status_code=201)
def submit_document_version_review(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    payload: SubmitReviewPayload,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
):
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "submit_review", code="project_submit_review_role_required", message="Owner or Editor role is required to submit review")
    raw_key = require_idempotency_key(idempotency_key)
    replay, record = begin_idempotent_operation(
        session,
        request.app.state.settings,
        scope=f"document.submit-review:{version_id}:{context.user_id}",
        raw_key=raw_key,
        request_payload={"project_id": str(project_id), "document_id": str(document_id), "version_id": str(version_id), "payload": payload.model_dump(mode="json")},
    )
    if replay is not None:
        return replay
    project = session.scalar(select(Project).where(Project.id == project.id).with_for_update())
    document = session.scalar(select(Document).where(Document.id == document_id).with_for_update())
    version = session.get(DocumentVersion, version_id)
    if document is None or document.project_id != project.id:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    if version is None or version.document_id != document.id or version.project_id != project.id:
        raise AppError("document_version_not_found", "Document version was not found", status_code=404)
    version = session.scalar(select(DocumentVersion).where(DocumentVersion.id == version.id).with_for_update())
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "submit_review", code="project_submit_review_role_required", message="Owner or Editor role is required to submit review")
    if version.lock_version != payload.lock_version:
        raise AppError("submission_evidence_stale", "Submission evidence changed; reload before submitting", status_code=409)
    projection = build_submission_evidence(session, project=project, document=document, version=version)
    if projection.evidence_revision != payload.evidence_revision:
        raise AppError("submission_evidence_stale", "Submission evidence changed; reload before submitting", status_code=409)
    if not projection.next_stage_allowed:
        raise AppError("submission_evidence_not_ready", "Submission evidence is not ready", status_code=409, details={"block_reasons": projection.block_reasons})
    approval = submit_review(
        session=session,
        actor_user_id=context.user_id,
        version=version,
        owner_user_id=payload.owner_user_id,
        request_id=request.state.request_id,
        evidence_revision=projection.evidence_revision,
        evidence_manifest=projection.manifest,
        evidence_generated_at=projection.generated_at,
    )
    session.flush()
    response = ApprovalRequestResponse.model_validate(approval)
    complete_idempotent_operation(record, response.model_dump(mode="json"), status_code=201)
    session.commit()
    session.refresh(approval)
    return response


@router.get(
    "/{document_id}/versions/{version_id}/submission-evidence",
    response_model=SubmissionEvidenceResponse,
)
def get_document_version_submission_evidence(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> SubmissionEvidenceResponse:
    project = _get_scoped_project(session, project_id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    projection = build_submission_evidence(session, project=project, document=document, version=version)
    detail = _knowledge_detail_response(session, project, document, version, context)
    capabilities = project_capabilities(
        session,
        project,
        user_id=context.user_id,
        visible_project_ids=set(context.visible_project_ids),
    )
    chat_rows = list(
        session.scalars(
            select(ChatRecord)
            .where(
                ChatRecord.document_version_id == version.id,
                ChatRecord.scope_mode == "document_staging",
                ChatRecord.deleted_at.is_(None),
            )
            .order_by(ChatRecord.asked_at, ChatRecord.id)
        )
    )
    hydrated_chat_citations = hydrate_citation_groups(
        session,
        [row.reference_docs for row in chat_rows],
        project_id=project.id,
        allowed_version_ids={version.id},
    )
    chat_records: list[ApprovalChatEvidence] = []
    for row, citations in zip(chat_rows, hydrated_chat_citations, strict=True):
        compact = compact_citation_view(row.answer, citations)
        chat_records.append(
            ApprovalChatEvidence(
                id=row.id,
                conversation_id=row.conversation_id,
                conversation_title=row.conversation_title,
                scope_mode=row.scope_mode,
                document_version_id=row.document_version_id,
                selected_document_version_ids=sorted(
                    {
                        UUID(str(value))
                        for value in (row.selected_document_version_ids or [])
                        if value
                    },
                    key=str,
                ),
                question=row.question,
                answer=compact.answer,
                reference_docs=compact.citations,
                evaluation=row.evaluation,
                revision_suggestion=row.revision_suggestion,
                created_by=row.created_by,
                asked_at=row.asked_at,
                answered_at=row.answered_at,
            )
        )
    validation_runs = [
        {
            "id": str(run.id),
            "status": run.status,
            "run_scope": run.run_scope,
            "total_count": run.total_count,
            "completed_count": run.completed_count,
            "failed_count": run.failed_count,
            "created_at": run.created_at,
            "completed_at": run.completed_at,
        }
        for run in session.scalars(
            select(ValidationRun)
            .where(
                ValidationRun.project_id == project.id,
                ValidationRun.document_version_id == version.id,
                ValidationRun.run_scope == "document_staging",
            )
            .order_by(ValidationRun.created_at, ValidationRun.id)
        )
    ]
    summary = projection.summary
    return SubmissionEvidenceResponse(
        detail=detail,
        evidence_revision=projection.evidence_revision,
        lock_version=version.lock_version,
        generated_at=projection.generated_at,
        next_stage_allowed=projection.next_stage_allowed,
        block_reasons=projection.block_reasons,
        can_submit_review=bool(capabilities["can_submit_review"]),
        creator=summary["creator"],
        manager=summary["manager"],
        owners=summary["owners"],
        models=summary["models"],
        content_type_counts=summary["content_type_counts"],
        chunk_count=summary["chunk_count"],
        tag_count=summary["tag_count"],
        average_confidence=summary["average_confidence"],
        graph=summary["graph"],
        chat_records=chat_records,
        validation_runs=validation_runs,
        reference_summary=reference_summary(session, version.id),
        overlap_group_count=detail.overlap_group_count,
        review_route=_review_route_response(session, context.user_id, project.id),
    )


def _review_route_response(session: Session, user_id: UUID, project_id: UUID) -> ReviewRouteResponse:
    route = resolve_review_route(session, user_id, project_id)

    def person(person_id):
        user = session.get(User, person_id) if person_id else None
        return ReviewRoutePerson(id=user.id, display_name=user.display_name) if user is not None else None

    return ReviewRouteResponse(mode=route.mode, reviewer=person(route.reviewer_id),
                               original_manager=person(route.original_manager_id), reason=route.reason)


@router.get("/{document_id}/lifecycle-impact", response_model=LifecycleImpactResponse)
def get_document_lifecycle_impact(
    project_id: UUID,
    document_id: UUID,
    status: str,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> LifecycleImpactResponse:
    project = _get_scoped_project(session, project_id, context)
    document = session.get(Document, document_id)
    if document is None or document.project_id != project.id:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    return _lifecycle_impact(session, document, status)


@router.patch("/{document_id}/lifecycle", response_model=DocumentSummary)
def update_document_lifecycle(
    project_id: UUID,
    document_id: UUID,
    payload: LifecycleUpdatePayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> DocumentSummary:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "manage_documents", code="project_editor_required", message="Project Owner or Editor relationship is required for document lifecycle changes")
    document = session.get(Document, document_id)
    if document is None or document.project_id != project.id:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    if document.lock_version != payload.lock_version:
        raise AppError("stale_document", "Document was changed by another request", status_code=409)
    if payload.status not in {"active", "inactive", "deleted"}:
        raise AppError("invalid_lifecycle_status", "Lifecycle status must be active, inactive, or deleted", status_code=422)
    impact = _lifecycle_impact(session, document, payload.status)
    if payload.status == "deleted":
        # CHG-452 REVDEL452-001: a document under review is not deleted; cancel the submission first. The pending
        # requests are locked so a concurrent cancel or decision cannot slip between this check and the delete.
        pending = list(session.scalars(select(ApprovalRequest.id).where(
            ApprovalRequest.document_id == document.id, ApprovalRequest.status.in_(PENDING_REVIEW_STATUSES)).with_for_update()))
        if pending:
            raise AppError("document_review_pending", "This document is under review; ask the reviewer to return it before deleting", status_code=409,
                           details={"pending_review_count": len(pending)})
    if impact.requires_confirmation and not payload.impact_confirmed:
        raise AppError("impact_confirmation_required", "Lifecycle transition requires impact confirmation", status_code=422)
    manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document.id, ActiveVersionManifest.index_ready.is_(True)))
    if payload.status == "active" and manifest is None:
        raise AppError("active_manifest_required", "Document requires a ready active manifest before activation", status_code=409)
    cancelled_runs = 0
    was_deleted = bool(document.is_deleted)
    relink: dict[str, int] = {}
    released_keys: set[str] = set()
    changed_sources: set[UUID] = set()
    if payload.status == "deleted":
        document.status = "deleted"
        document.is_deleted = True
        # CHG-444 QUEUE444-001/002: a not-started extraction leaves the dispatch queue with the document.
        cancelled_runs = cancel_queued_extractions(session, document)
        if not was_deleted:
            # CHG-447 RELINK447-001: references to the deleted document are released and retried elsewhere.
            relink["references_released"] = release_deleted_target(session, project.id, document.id, keys_out=released_keys)
            relink["references_resolved"], changed_sources = resolve_pending_for(session, project.id, [document.title, *released_keys])
    else:
        if was_deleted:
            # REN442-004 G5-A: a deleted document's name may have been reused meanwhile.
            ensure_title_available(session, document.title, visible_project_ids=set(context.visible_project_ids), exclude_document_id=document.id, source_type=document.source_type)
        document.status = payload.status
        document.is_deleted = False
        if was_deleted:
            # CHG-447 RELINK447-002: a restored document can take its references back.
            relink["references_resolved"], changed_sources = resolve_pending_for(session, project.id, [document.title])
    # CHG-607 GRAPHDATA607-001 / REFSYNC607-001: visibility, counts and tags follow the lifecycle, and only the edges
    # touching this document and the documents whose references changed are synchronized.
    from app.domain.graph_layers import refresh_document_state, refresh_document_tags
    from app.domain.graph_references import sync_reference_edges
    refresh_document_state(session, [document.id])
    sync_reference_edges(session, request.app.state.settings, project.id, {document.id, *changed_sources})
    refresh_document_tags(session, [document.id])
    document.lock_version += 1
    # CHG-602 SCOPE602-001: an inactive or deleted document leaves the published index; an active one returns to it.
    from app.domain.published_index_reconcile import enqueue_published_index_reconcile
    enqueue_published_index_reconcile(session, project=project, document_id=document.id)
    event_type = {"active": "source_activated", "inactive": "source_deactivated", "deleted": "source_deleted"}[payload.status]
    create_source_reference_events(session, source_document=document, event_type=event_type)
    add_audit(session, actor_user_id=context.user_id, action="document.lifecycle.update", resource_type="document", resource_id=document.id, result="success", request_id=request.state.request_id, summary={"status": payload.status, "reason": payload.reason, "impact": impact.model_dump(mode="json"), "cancelled_extraction_runs": cancelled_runs, **relink})
    session.commit()
    version = session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == document.id, DocumentVersion.content_update_cancelled.is_(False)).order_by(DocumentVersion.created_at.desc()).limit(1))
    pipeline = session.scalar(select(PipelineRun).where(PipelineRun.document_id == document.id, ~hidden_cancelled_run()).order_by(PipelineRun.created_at.desc()).limit(1))
    return _project_document(session, document, version, pipeline, visible_project_ids=set(context.visible_project_ids), capabilities=project_capabilities(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids)))


@router.post("/{document_id}/versions/{version_id}/stations/{station}/confirm", response_model=KnowledgeDetailResponse)
def confirm_extraction_station(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    station: int,
    payload: StationConfirmPayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> KnowledgeDetailResponse:
    """CHG-442 STAGE442-002: confirm stations 1-3; the next station's steps start only after this."""
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "edit_content", code="project_editor_required", message="Owner or Editor role is required to confirm an extraction station")
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    session.refresh(version, with_for_update=True)
    already = {row.station: row.status for row in station_rows(session, version.id).values()}.get(station) == "confirmed"
    run = confirm_station(session, project=project, document=document, version=version, station=station,
                          actor_user_id=context.user_id, lock_version=payload.lock_version if not already else version.lock_version)
    if not already:
        add_audit(session, actor_user_id=context.user_id, action="knowledge.station.confirm", resource_type="document_version", resource_id=version.id,
                  result="success", request_id=request.state.request_id, summary={"station": station, "pipeline_id": str(run.id) if run else None})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.post("/{document_id}/versions/{version_id}/stations/{station}/reopen", response_model=KnowledgeDetailResponse)
def reopen_extraction_station(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    station: int,
    payload: StationConfirmPayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> KnowledgeDetailResponse:
    """CHG-442 STAGE442-009: return to a finished station; later stations wait to be done and confirmed again."""
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "edit_content", code="project_editor_required", message="Owner or Editor role is required to reopen an extraction station")
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    session.refresh(version, with_for_update=True)
    summary = reopen_station(session, project=project, document=document, version=version, station=station, lock_version=payload.lock_version)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.station.reopen", resource_type="document_version", resource_id=version.id,
              result="success", request_id=request.state.request_id, summary=summary)
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.post("/{document_id}/versions/{version_id}/station-revision", response_model=KnowledgeDetailResponse, status_code=201)
def create_extraction_station_revision(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    payload: StationConfirmPayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> KnowledgeDetailResponse:
    """CHG-442 STAGE442-010: a rejected (or published) version gets a new revision that starts at station 1."""
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "edit_content", code="project_editor_required", message="Owner or Editor role is required to start a revision")
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    session.refresh(document, with_for_update=True)
    session.refresh(version, with_for_update=True)
    revision = create_station_revision(session, project=project, document=document, source=version, actor_user_id=context.user_id, lock_version=payload.lock_version)
    document.lock_version += 1
    add_audit(session, actor_user_id=context.user_id, action="knowledge.station.revision", resource_type="document_version", resource_id=revision.id,
              result="success", request_id=request.state.request_id, summary={"source_version_id": str(version.id), "version_label": revision.version_label})
    session.commit()
    return _knowledge_detail_response(session, project, document, revision, context)


@router.patch("/{document_id}/title", response_model=DocumentSummary)
def rename_document(
    project_id: UUID,
    document_id: UUID,
    payload: DocumentRenamePayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> DocumentSummary:
    """CHG-442 REN442-001/003/004: rename a document; content, versions and review state are unchanged."""
    project = _get_scoped_project(session, project_id, context)
    visible = set(context.visible_project_ids)
    require_project_operation(session, project.id, context.user_id, visible, "manage_documents", code="project_editor_required", message="Owner or Editor role is required to rename a document")
    document = session.scalar(select(Document).where(Document.id == document_id).with_for_update())
    if document is None or document.project_id != project.id or document.is_deleted:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    if document.source_type == "project_reference":
        # A linked reference shows its source document's name (REN442-004 G2-A).
        raise AppError("document_rename_reference", "Referenced documents keep the source document name", status_code=409)
    if document.lock_version != payload.lock_version:
        raise AppError("stale_document", "Document was changed by another request", status_code=409)
    title = validate_title(payload.title)
    old_title = document.title
    if title != old_title:
        document.title_key = ensure_title_available(session, title, visible_project_ids=visible, exclude_document_id=document.id, source_type=document.source_type)
        document.title = title
        document.lock_version += 1
        # CHG-607 REFSYNC607-002: references the old or the new name can resolve differently are retried.
        resolved, sources = resolve_pending_for(session, project.id, [old_title, title])
        if resolved:
            # REN442-003: references that now resolve also update the formal graph (REF442-005), edges touching
            # the changed documents only (REFSYNC607-001).
            from app.domain.graph_references import sync_reference_edges
            sync_reference_edges(session, request.app.state.settings, project.id, {document.id, *sources})
        add_audit(session, actor_user_id=context.user_id, action="document.rename", resource_type="document", resource_id=document.id, result="success", request_id=request.state.request_id, summary={"old_title": old_title, "new_title": title, "references_resolved": resolved})
        session.commit()
    version = session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == document.id, DocumentVersion.content_update_cancelled.is_(False)).order_by(DocumentVersion.created_at.desc()).limit(1))
    pipeline = session.scalar(select(PipelineRun).where(PipelineRun.document_id == document.id, ~hidden_cancelled_run()).order_by(PipelineRun.created_at.desc()).limit(1))
    return _project_document(session, document, version, pipeline, visible_project_ids=visible, capabilities=project_capabilities(session, project, user_id=context.user_id, visible_project_ids=visible))


@router.get("/{document_id}/versions/{version_id}/pipelines/{pipeline_id}", response_model=PipelineRunDetail)
def get_pipeline_detail(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    pipeline_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> PipelineRunDetail:
    project = _get_scoped_project(session, project_id, context)
    document, version, pipeline = _scoped_document_version_pipeline(session, project.id, document_id, version_id, pipeline_id)
    return _pipeline_detail(pipeline)


@router.get("/{document_id}/knowledge", response_model=KnowledgeDetailResponse)
def get_document_knowledge_detail(
    project_id: UUID,
    document_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    document = session.get(Document, document_id)
    if document is None or document.project_id != project.id:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    version = session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == document.id, DocumentVersion.project_id == project.id, DocumentVersion.content_update_cancelled.is_(False)).order_by(DocumentVersion.created_at.desc()).limit(1))
    if version is None:
        raise AppError("document_version_not_found", "Document version was not found", status_code=404)
    return _knowledge_detail_response(session, project, document, version, context)


@router.get("/{document_id}/versions/{version_id}/processing-debug", response_model=ProcessingDebugResponse)
def get_processing_debug(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProcessingDebugResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(
        session,
        project.id,
        context.user_id,
        set(context.visible_project_ids),
        "extract",
        code="processing_debug_role_required",
        message="Owner or Editor role is required to inspect processing diagnostics",
    )
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    artifact = resolve_markdown_artifact(session, version)
    nodes: list[ProcessingDebugNode] = []
    warnings: list[dict[str, object]] = []
    parser_version: str | None = None
    if artifact.text is not None:
        structure = MarkdownStructureParser().parse(artifact.text)
        parser_version = structure.parser_version
        warnings = list(structure.warnings)
        nodes = [
            ProcessingDebugNode(
                id=node.id,
                type=node.type,
                text=node.text,
                markdown=node.markdown,
                start_offset=node.start_offset,
                end_offset=node.end_offset,
                sequence=node.sequence,
                heading_path=list(node.heading_path),
                heading_level=node.heading_level,
                metadata=node.metadata,
            )
            for node in structure.nodes
        ]
    chunks = _active_chunks(session, project.id, document.id, version.id)
    chunk_debug = [
        ProcessingDebugChunk(
            id=chunk.id,
            chunk_index=chunk.chunk_index,
            sequence=chunk.sequence,
            stable_chunk_key=chunk.stable_chunk_key,
            raw_markdown=chunk.markdown_content,
            display_markdown=chunk.display_markdown,
            display_text=chunk.content,
            retrieval_text=chunk.retrieval_text,
            heading_path=list(chunk.heading_path or []),
            token_count=chunk.token_count,
            embedding_content_hash=chunk.embedding_content_hash,
            source_mapping=normalize_source_mappings(chunk.content, chunk.source_mapping, artifact.text),
            processing_metadata=chunk.chunk_strategy or {},
        )
        for chunk in chunks
    ]
    strategy = version.chunk_strategy or {}
    return ProcessingDebugResponse(
        document_id=document.id,
        document_version_id=version.id,
        markdown_artifact_status=artifact.status,
        raw_markdown=artifact.text,
        parser_version=parser_version or strategy.get("parser_version"),
        warnings=warnings,
        nodes=nodes,
        chunks=chunk_debug,
        processing_versions={
            key: strategy.get(key)
            for key in ("parser_version", "chunker_version", "normalizer_version", "tokenizer_version", "effective_chunk_config")
            if strategy.get(key) is not None
        },
    )


@router.post("/{document_id}/versions/{version_id}/chunks/manual", response_model=KnowledgeDetailResponse)
def create_manual_chunk(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    payload: ManualChunkCreatePayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "edit_content", code="project_editor_required", message="Owner or Editor role is required to edit chunks")
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_manual_edit_allowed(session, version, payload.lock_version)
    content = payload.content.strip()
    if not content:
        raise AppError("manual_chunk_blank", "Manual chunk content cannot be blank", status_code=422)
    if payload.end_offset <= payload.start_offset:
        raise AppError("manual_chunk_range_invalid", "Manual chunk range is invalid", status_code=422)
    markdown_artifact = resolve_markdown_artifact(session, version)
    expected_scope = "canonical_markdown" if payload.view_mode == "markdown" else "source_anchor"
    offset_scope = payload.offset_scope or expected_scope
    offset_unit = payload.offset_unit or "unicode_code_point"
    if markdown_artifact.text is None or (offset_scope != expected_scope and offset_scope != "canonical_markdown"):
        raise AppError("chunk_source_mapping_invalid", "Chunk source mapping could not be resolved", status_code=422)
    resolved_manual_mapping = resolve_manual_source_mapping(
        content=content,
        markdown=markdown_artifact.text,
        source_anchor=payload.source_anchor,
        start_offset=payload.start_offset,
        end_offset=payload.end_offset,
        offset_scope=offset_scope,
        offset_unit=offset_unit,
    )
    if resolved_manual_mapping is None:
        raise AppError("chunk_source_mapping_invalid", "Chunk source mapping could not be resolved", status_code=422)
    resolved_manual_mapping["view_mode"] = payload.view_mode
    chunks = _active_chunks(session, project.id, document.id, version.id)
    manual_start = int(resolved_manual_mapping["markdown_start_offset"])
    manual_end = int(resolved_manual_mapping["markdown_end_offset"])
    overlaps: list[tuple[Chunk, dict[str, object], int, int]] = []
    for chunk in chunks:
        normalized = normalize_source_mappings(chunk.content, chunk.source_mapping, markdown_artifact.text)
        mapping = next((item for item in normalized if item.get("mapping_status") == "resolved"
                        and int(item["markdown_start_offset"]) < manual_end
                        and int(item["markdown_end_offset"]) > manual_start), None)
        if mapping is None:
            continue
        start = int(mapping["markdown_start_offset"])
        end = int(mapping["markdown_end_offset"])
        if end <= manual_start or start >= manual_end:
            continue
        overlaps.append((chunk, mapping, start, end))

    overlap_ids = [str(chunk.id) for chunk, _mapping, _start, _end in overlaps]
    if any(start == manual_start and end == manual_end for _chunk, _mapping, start, end in overlaps):
        raise AppError("manual_chunk_duplicate_range", "A chunk with exactly this range already exists", status_code=409)
    inherited = overlaps[0][0] if overlaps else None
    config_snapshot = _manual_chunk_config_snapshot(version)
    # CHG-442 CHUNK442-002: existing chunks stay unchanged; overlaps are allowed and reported (CHUNK442-003).

    manual_raw_markdown = markdown_artifact.text[manual_start:manual_end]
    manual_representation = build_manual_chunk_representation(
        raw_markdown=manual_raw_markdown,
        document_title=document.title,
        inherited_heading_path=inherited.heading_path if inherited else None,
        inherited_heading_level=inherited.heading_level if inherited else None,
        content_type=inherited.content_type if inherited else None,
        config_snapshot=config_snapshot,
    )
    manual_chunk = Chunk(
        id=uuid4(),
        project_id=project.id,
        document_id=document.id,
        document_version_id=version.id,
        chunk_index=0,
        title="Manual Chunk",
        content=manual_representation.display_text,
        markdown_content=manual_representation.raw_markdown,
        display_markdown=manual_representation.display_markdown,
        retrieval_text=manual_representation.retrieval_text,
        embedding_content_hash=manual_representation.embedding_content_hash,
        content_type=manual_representation.content_type,
        content_hash=manual_representation.content_hash,
        section_path=" > ".join(manual_representation.heading_path) or None,
        heading_path=list(manual_representation.heading_path) or None,
        heading_level=manual_representation.heading_level,
        page_start=resolved_manual_mapping.get("page_start") or resolved_manual_mapping.get("page"),
        page_end=resolved_manual_mapping.get("page_end") or resolved_manual_mapping.get("page"),
        stable_chunk_key=manual_representation.stable_chunk_key,
        start_offset=manual_start,
        end_offset=manual_end,
        source_mapping=[resolved_manual_mapping],
        chunk_strategy={**manual_representation.processing_metadata, "source": "manual", "overlapping_chunk_ids": overlap_ids},
        embedding_model_id=version.embedding_model_id,
        token_count=manual_representation.token_count,
        confidence_score=1,
        status="active",
        is_manual_edited=True,
        edited_by=context.user_id,
        lineage_id=uuid4(),
        revision=0,
        change_type="manual_create",
    )
    manual_chunk.chunk_index = _next_chunk_index(session, version.id)
    session.add(manual_chunk)
    session.flush()
    _reindex_active_chunks(session, project.id, document.id, version.id)
    extract_version_references(session, version, actor_user_id=context.user_id)  # REF442-001: new chunks only
    version.lock_version += 1
    # At station 2 nothing downstream exists yet; station 4 builds vectors and indexes once (STAGE442-006).
    reconciliation = None if paused_station(session, version.id) == 2 else queue_chunk_artifact_reconciliation(session, version, actor_user_id=context.user_id)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.chunk.manual_create", resource_type="document_version", resource_id=version.id, result="success", request_id=request.state.request_id, summary={"document_id": str(document.id), "manual_chunk_id": str(manual_chunk.id), "overlapping_chunk_ids": overlap_ids, "start_offset": manual_start, "end_offset": manual_end, "content_length": len(content), "reconciliation_id": str(reconciliation.id) if reconciliation else None})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.patch("/{document_id}/versions/{version_id}/chunks/{chunk_id}", response_model=KnowledgeDetailResponse)
def edit_chunk(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    chunk_id: UUID,
    payload: ChunkEditPayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "edit_content", code="project_editor_required", message="Owner or Editor role is required to edit chunks")
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_manual_edit_allowed(session, version, payload.lock_version)
    chunk = session.scalar(
        select(Chunk)
        .where(
            Chunk.id == chunk_id,
            Chunk.project_id == project.id,
            Chunk.document_id == document.id,
            Chunk.document_version_id == version.id,
            Chunk.status == "active",
        )
        .with_for_update()
    )
    if chunk is None:
        raise AppError("chunk_not_found", "Chunk was not found", status_code=404)
    if payload.content != chunk.content or (payload.markdown_content is not None and payload.markdown_content != chunk.markdown_content):
        source,revision,digest = current_content(session,version)
        ranges = editor_source(session,project,document,version,context,request.app.state.settings,chunk.id)["selection_ranges"]
        if len(ranges) != 1:
            raise AppError("chunk_content_source_unresolved","Use full document editing for this chunk",status_code=409)
        start,end = ranges[0]["start"],ranges[0]["end"]
        replacement_source = payload.markdown_content if payload.markdown_content is not None else payload.content
        update = ContentUpdatePayload(document_lock_version=document.lock_version,lock_version=payload.lock_version,
            base_content_revision=revision,base_canonical_sha256=digest,markdown=source[:start]+replacement_source+source[end:])
        queue_content_update(session,project,document,version,update,context.user_id,request.app.state.settings,request.state.request_id)
        session.commit()
        return _knowledge_detail_response(session,project,document,version,context)
    content = payload.content.strip()
    if not content:
        raise AppError("manual_chunk_blank", "Manual chunk content cannot be blank", status_code=422)
    for mapping in payload.source_mapping:
        if not str(mapping.get("source_anchor") or "").strip():
            raise AppError("chunk_source_mapping_invalid", "Every source mapping requires a source anchor", status_code=422)
    raw_markdown = payload.markdown_content if payload.markdown_content is not None and payload.markdown_content.strip() else chunk.markdown_content or content
    representation = build_manual_chunk_representation(
        raw_markdown=raw_markdown,
        document_title=document.title,
        inherited_heading_path=chunk.heading_path,
        inherited_heading_level=chunk.heading_level,
        content_type=chunk.content_type,
        config_snapshot=_manual_chunk_config_snapshot(version),
    )
    now = datetime.now(UTC)
    replacement = Chunk(
        id=uuid4(),
        project_id=chunk.project_id,
        document_id=chunk.document_id,
        document_version_id=chunk.document_version_id,
        chunk_index=chunk.chunk_index,
        title=payload.title,
        content=representation.display_text,
        markdown_content=representation.raw_markdown,
        display_markdown=representation.display_markdown,
        retrieval_text=representation.retrieval_text,
        embedding_content_hash=representation.embedding_content_hash,
        content_type=representation.content_type,
        content_hash=representation.content_hash,
        section_path=" > ".join(representation.heading_path) or None,
        heading_path=list(representation.heading_path) or None,
        heading_level=representation.heading_level,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        sequence=chunk.sequence,
        start_offset=chunk.start_offset,
        end_offset=chunk.end_offset,
        source_mapping=payload.source_mapping,
        stable_chunk_key=representation.stable_chunk_key,
        chunk_strategy={**(chunk.chunk_strategy or {}), **representation.processing_metadata, "source": "manual_edit", "parent_chunk_id": str(chunk.id)},
        embedding_model_id=chunk.embedding_model_id,
        token_count=representation.token_count,
        confidence_score=1,
        status="active",
        is_manual_edited=True,
        edited_by=context.user_id,
        lineage_id=chunk.lineage_id or chunk.id,
        parent_chunk_id=chunk.id,
        revision=(chunk.revision or 0) + 1,
        change_type="manual_edit",
        created_at=now,
        updated_at=now,
    )
    chunk.status = "superseded"
    chunk.superseded_at = now
    # Release the active-index slot before INSERT, and only link back after the
    # replacement exists. Flushes share this transaction; no partial commit.
    session.flush()
    session.add(replacement)
    session.flush()
    chunk.superseded_by_id = replacement.id
    chunk.chunk_strategy = {**(chunk.chunk_strategy or {}), "superseded_by": str(replacement.id), "superseded_at": now.isoformat()}
    for tag in session.scalars(select(ChunkTag).where(ChunkTag.chunk_id == chunk.id)):
        session.add(
            ChunkTag(
                chunk_id=replacement.id,
                tag_id=tag.tag_id,
                source=tag.source,
                confidence_score=tag.confidence_score,
                metadata_=tag.metadata_,
                created_by=tag.created_by,
                created_at=tag.created_at,
            )
        )
    extract_version_references(session, version, actor_user_id=context.user_id)  # REF442-001: new chunks only
    version.lock_version += 1
    reconciliation = None if paused_station(session, version.id) == 2 else queue_chunk_artifact_reconciliation(session, version, actor_user_id=context.user_id)
    add_audit(
        session,
        actor_user_id=context.user_id,
        action="knowledge.chunk.edit",
        resource_type="chunk",
        resource_id=replacement.id,
        result="success",
        request_id=request.state.request_id,
        summary={"parent_chunk_id": str(chunk.id), "lineage_id": str(replacement.lineage_id), "revision": replacement.revision, "reconciliation_id": str(reconciliation.id) if reconciliation else None},
    )
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.delete("/{document_id}/versions/{version_id}/chunks/{chunk_id}", response_model=KnowledgeDetailResponse)
def delete_chunk(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    chunk_id: UUID,
    lock_version: int,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> KnowledgeDetailResponse:
    try:
        return _delete_chunk_transaction(project_id, document_id, version_id, chunk_id,
                                         lock_version, request, context, session)
    except DBAPIError as exc:
        session.rollback()
        code = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if code in {"23503", "40001", "40P01", "55P03"}:
            raise reference_conflict() from None
        raise
    except Exception:
        session.rollback()
        raise


def _delete_chunk_transaction(project_id: UUID, document_id: UUID, version_id: UUID,
                              chunk_id: UUID, lock_version: int, request: Request,
                              context: IdentityContext, session: Session) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "edit_content", code="project_editor_required", message="Owner or Editor role is required to delete chunks")
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    # Governance parents first, then Version before Chunk. Never hold Version
    # while waiting for Project owned by a tag/review/archive transaction.
    _lock_manual_edit_scope(session, version)
    chunk = session.scalar(select(Chunk).where(
        Chunk.id == chunk_id,
        Chunk.project_id == project.id,
        Chunk.document_id == document.id,
        Chunk.document_version_id == version.id,
        Chunk.status == "active",
    ).with_for_update())
    if chunk is None:
        raise AppError("chunk_not_found", "Chunk was not found", status_code=404)
    _ensure_manual_edit_allowed(session, version, lock_version)
    deleted_index = chunk.chunk_index
    lineage_id, revision = chunk.lineage_id, chunk.revision
    deleted = delete_candidate_chunk(session, version, chunk, actor_id=context.user_id,
                                     request_id=request.state.request_id)
    orphan_ids = _delete_orphan_tags(session, list(deleted.tag_ids))
    _reindex_active_chunks(session, project.id, document.id, version.id)
    version.lock_version += 1
    reconciliation = None if paused_station(session, version.id) == 2 else queue_chunk_artifact_reconciliation(session, version, actor_user_id=context.user_id)
    add_audit(
        session,
        actor_user_id=context.user_id,
        action="knowledge.chunk.delete",
        resource_type="chunk",
        resource_id=chunk_id,
        result="success",
        request_id=request.state.request_id,
        summary={
            "project_id": str(project.id), "document_id": str(document.id), "document_version_id": str(version.id),
            "chunk_id": str(chunk_id), "chunk_index": deleted_index,
            "lineage_id": str(lineage_id), "revision": revision, "reconciliation_id": str(reconciliation.id) if reconciliation is not None else None,  # none at station 2 (F454-CHUNKDEL-01)
            "orphan_tag_count": len(orphan_ids), "chat_count": deleted.chat_count,
            "validation_item_count": deleted.validation_item_count, "vector_count": deleted.vector_count,
            "reference_count": deleted.reference_count,
        },
    )
    for tag_id in orphan_ids:
        add_audit(session, actor_user_id=context.user_id, action="knowledge.chunk.orphan_tag.delete",
                  resource_type="tag", resource_id=tag_id, result="success", request_id=request.state.request_id,
                  summary={"project_id": str(project.id), "document_version_id": str(version.id), "chunk_id": str(chunk_id)})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.post("/{document_id}/versions/{version_id}/chunks/{chunk_id}/tags", response_model=KnowledgeDetailResponse)
def add_chunk_tag(project_id: UUID, document_id: UUID, version_id: UUID, chunk_id: UUID, payload: KnowledgeTagCreatePayload, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> KnowledgeDetailResponse:
    return _mutate_chunk_tag(project_id, document_id, version_id, chunk_id, payload.tag_text, "manual", request, context, session)


@router.delete("/{document_id}/versions/{version_id}/chunks/{chunk_id}/tags/{tag_id}", response_model=KnowledgeDetailResponse)
def delete_chunk_tag(project_id: UUID, document_id: UUID, version_id: UUID, chunk_id: UUID, tag_id: UUID, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    _require_tag_edit_permission(session, project.id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_tag_mutable(session, project, version, "knowledge.chunk_tag.delete")
    chunk = _get_active_chunk(session, project.id, document.id, version.id, chunk_id)
    link = session.get(ChunkTag, (chunk.id, tag_id))
    if link is None:
        raise AppError("chunk_tag_not_found", "Chunk tag was not found", status_code=404)
    session.delete(link)
    _refresh_tag_preview(session, project, document, version)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.chunk_tag.delete", resource_type="chunk", resource_id=chunk.id, result="success", request_id=request.state.request_id, summary={"tag_id": str(tag_id)})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.post("/{document_id}/versions/{version_id}/chunks/{chunk_id}/tags/auto", response_model=KnowledgeDetailResponse)
def auto_tag_chunk(project_id: UUID, document_id: UUID, version_id: UUID, chunk_id: UUID, payload: KnowledgeAutoTagPayload, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    _require_tag_edit_permission(session, project.id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_tag_mutable(session, project, version, "knowledge.chunk_tag.auto", lock=False)
    chunk = _get_active_chunk(session, project.id, document.id, version.id, chunk_id)
    # CHG-527 TAGLOCK527-001: no transaction or row lock while the Tagging model answers; lock and check again after.
    result, usage = _llm_tags(session, project, chunk.content, payload.max_tags, allow_empty=True, usage_purpose="chunk_auto_tag", actor_user_id=context.user_id, document_id=document.id, version_id=version.id, chunk_id=chunk.id, correlation_id=getattr(request.state, "request_id", None))
    chunk = _locked_after_model_call(session, usage, lambda: (
        _ensure_tag_mutable(session, project, version, "knowledge.chunk_tag.auto"),
        _get_active_chunk(session, project.id, document.id, version.id, chunk.id))[1])  # an edit replaces the chunk: 404
    record_model_usage(session, **usage)
    _delete_rule_chunk_tags(session, chunk.id)
    for tag_text in _result_tags(result):
        _attach_chunk_tag(session, project.id, chunk.id, tag_text, "llm", context.user_id, _tag_metadata(result))
    _refresh_tag_preview(session, project, document, version)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.chunk_tag.auto", resource_type="chunk", resource_id=chunk.id, result="success", request_id=request.state.request_id, summary={"tag_count": len(_result_tags(result)), "llm_model_id": str(project.llm_model_id) if project.llm_model_id else None})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.post("/{document_id}/versions/{version_id}/tags", response_model=KnowledgeDetailResponse)
def add_document_tag(project_id: UUID, document_id: UUID, version_id: UUID, payload: KnowledgeTagCreatePayload, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> KnowledgeDetailResponse:
    return _mutate_document_tag(project_id, document_id, version_id, payload.tag_text, "manual", request, context, session)


@router.delete("/{document_id}/versions/{version_id}/tags/{tag_id}", response_model=KnowledgeDetailResponse)
def delete_document_tag(project_id: UUID, document_id: UUID, version_id: UUID, tag_id: UUID, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    _require_tag_edit_permission(session, project.id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_tag_mutable(session, project, version, "knowledge.document_tag.delete")
    link = session.get(DocumentVersionTag, (version.id, tag_id))
    if link is None:
        raise AppError("document_tag_not_found", "Document tag was not found", status_code=404)
    session.delete(link)
    _refresh_tag_preview(session, project, document, version)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.document_tag.delete", resource_type="document_version", resource_id=version.id, result="success", request_id=request.state.request_id, summary={"tag_id": str(tag_id)})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.post("/{document_id}/versions/{version_id}/tags/auto", response_model=KnowledgeDetailResponse)
def auto_tag_document(project_id: UUID, document_id: UUID, version_id: UUID, payload: KnowledgeAutoTagPayload, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    _require_tag_edit_permission(session, project.id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_tag_mutable(session, project, version, "knowledge.document_tag.auto", lock=False)
    text = _document_tag_text(session, project.id, document.id, version.id)
    ask = lambda source, end_transaction: _llm_tags(session, project, source, payload.max_tags, usage_purpose="document_auto_tag", actor_user_id=context.user_id, document_id=document.id, version_id=version.id, correlation_id=getattr(request.state, "request_id", None), end_transaction=end_transaction)  # noqa: E731
    # CHG-527 TAGLOCK527-001: no transaction or row lock while the Tagging model answers; lock and check again after.
    result, usage = ask(text, True)
    current = _locked_after_model_call(session, usage, lambda: (
        _ensure_tag_mutable(session, project, version, "knowledge.document_tag.auto"),
        _document_tag_text(session, project.id, document.id, version.id))[1])
    if current != text:
        # D527-03: the text changed while the model answered; ask again as before, holding the lock.
        record_model_usage(session, **usage)
        result, usage = ask(current, False)
    record_model_usage(session, **usage)
    _delete_rule_document_tags(session, version.id)
    for tag_text in _result_tags(result):
        _attach_document_tag(session, project.id, version.id, tag_text, "llm", context.user_id, _tag_metadata(result))
    _refresh_tag_preview(session, project, document, version)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.document_tag.auto", resource_type="document_version", resource_id=version.id, result="success", request_id=request.state.request_id, summary={"tag_count": len(_result_tags(result)), "llm_model_id": str(project.llm_model_id) if project.llm_model_id else None})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


@router.get("/{document_id}/versions/{version_id}/original-file")
def stream_original_file(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
):
    project = _get_scoped_project(session, project_id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    remote = _stored_version_object(request, version)
    return _object_response(
        body=remote.body,
        content_type=version.mime_type or remote.content_type or _mime_type(version.canonical_extension),
        filename=_download_filename(document, version),
        disposition="inline",
    )


@router.get("/{document_id}/versions/{version_id}/preview")
def stream_file_preview(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
):
    project = _get_scoped_project(session, project_id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    extension = (version.canonical_extension or "").lower()
    remote = _stored_version_object(request, version)
    if extension == ".pdf":
        return _object_response(body=remote.body, content_type="application/pdf", filename=_download_filename(document, version), disposition="inline")
    if extension in {".txt", ".md", ".markdown", ".csv", ".json"}:
        return _object_response(body=remote.body, content_type="text/plain; charset=utf-8", filename=_download_filename(document, version), disposition="inline")
    raise AppError("preview_unsupported", "Preview is not supported for this file type", status_code=415)


def _source_text(version: DocumentVersion, chunks: list[ApprovalChunkEvidence]) -> str | None:
    strategy = full_strategy(version)
    source_text = strategy.get("source_text")
    if isinstance(source_text, str) and source_text.strip():
        return source_text.strip()
    joined = "\n\n".join(chunk.content.strip() for chunk in chunks if chunk.content and chunk.content.strip())
    return joined or None


def _original_file_metadata(project_id: UUID, document_id: UUID, version: DocumentVersion, document_title: str) -> OriginalFileViewerMetadata:
    return original_file_metadata(project_id, document_id, version, document_title,
                                  mime_type=version.mime_type or _mime_type((version.canonical_extension or "").lower()))


def _scoped_document_version(session: Session, project_id: UUID, document_id: UUID, version_id: UUID) -> tuple[Document, DocumentVersion]:
    document = session.get(Document, document_id)
    version = session.get(DocumentVersion, version_id)
    if document is None or version is None or document.project_id != project_id or version.project_id != project_id or version.document_id != document.id or document.is_deleted or document.status == "deleted":
        raise AppError("document_version_not_found", "Document version was not found", status_code=404)
    return document, version


def _is_review_locked(version: DocumentVersion) -> bool:
    return version.status in REVIEW_LOCKED_VERSION_STATUSES


def _ensure_not_review_locked(version: DocumentVersion, action: str) -> None:
    if not _is_review_locked(version):
        return
    raise AppError(
        "document_version_review_locked",
        "Document version is locked while it is in review or waiting for publish",
        status_code=409,
        details={"version_id": str(version.id), "status": version.status, "action": action},
    )


def _stored_version_object(request: Request, version: DocumentVersion):
    if not version.storage_bucket or not version.storage_key:
        raise AppError("original_file_unavailable", "Original file is unavailable", status_code=404)
    storage = S3ObjectStorage(request.app.state.settings)
    return storage.get_object(bucket=version.storage_bucket, key=version.storage_key, max_bytes=request.app.state.settings.max_upload_size_mb * 1024 * 1024)


def _download_filename(document: Document, version: DocumentVersion) -> str:
    """REN442-002: current document name plus the version's original extension; never the S3 hash name."""
    extension = version.canonical_extension or PurePath(version.original_file_name or "").suffix.lower()
    return f"{document.title}{extension}"


def _object_response(*, body: bytes, content_type: str, filename: str, disposition: str) -> StreamingResponse:
    safe_filename = filename.replace("\r", "").replace("\n", "").replace("/", "_").replace("\\", "_")
    encoded = quote(safe_filename)
    return StreamingResponse(
        iter([body]),
        media_type=content_type,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _mime_type(extension: str | None) -> str:
    if extension == ".pdf":
        return "application/pdf"
    if extension == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if extension == ".doc":
        return "application/msword"
    if extension in {".txt", ".md", ".markdown", ".csv", ".json"}:
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


@router.post("/{document_id}/versions/{version_id}/pipelines/{pipeline_id}/retry", response_model=PipelineRunDetail)
def retry_pipeline(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    pipeline_id: UUID,
    payload: RetryPipelineStepPayload,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> PipelineRunDetail:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "extract", code="project_editor_required", message="Owner or Editor role is required to retry extraction")
    document, version, pipeline = _scoped_document_version_pipeline(session, project.id, document_id, version_id, pipeline_id)
    _ensure_not_review_locked(version, "document.pipeline.retry")
    if pipeline.run_type == "document_content_update":
        job = session.scalar(select(DocumentContentUpdate).where(DocumentContentUpdate.pipeline_run_id == pipeline.id))
        if job is None:
            raise AppError("content_update_not_found","Content update was not found",status_code=404)
        retry_content_update(session,project,version,job,version.lock_version)
        session.commit()
        return _pipeline_detail(pipeline)
    pipeline = retry_failed_step(session=session, settings=request.app.state.settings, project=project, document=document, version=version, pipeline=pipeline, step_name=payload.step_name)
    add_audit(session, actor_user_id=context.user_id, action="document.pipeline.retry", resource_type="pipeline_run", resource_id=pipeline.id, result="success", request_id=request.state.request_id, summary={"document_id": str(document.id), "version_id": str(version.id), "step_name": payload.step_name})
    session.commit()
    return _pipeline_detail(pipeline)


def _knowledge_detail_response(session: Session, project: Project, document: Document, version: DocumentVersion, context: IdentityContext) -> KnowledgeDetailResponse:
    pipeline = effective_pipeline(session, version.id)
    chunks = _active_chunks(session, project.id, document.id, version.id)
    pipeline_detail = _pipeline_detail(pipeline) if pipeline else None
    markdown_artifact = resolve_markdown_artifact(session, version)
    tags = _chunk_tag_details_map(session, [chunk.id for chunk in chunks])
    chunk_evidence = [_chunk_evidence(chunk, tags[chunk.id], markdown_artifact.text) for chunk in chunks]
    source_text = _source_text(version, chunk_evidence)
    markdown_available_count = sum(1 for chunk in chunk_evidence if chunk.markdown_content)
    missing_markdown_count = len(chunk_evidence) - markdown_available_count
    manual_edit_enabled, manual_edit_reason = _manual_edit_state(session, version, pipeline, context)
    artifact_status, next_stage_allowed, next_stage_block_reason = chunk_artifact_state(version, len(chunks), session=session, chunks=chunks)
    published_ready = document.status == "active" and version.status == "active" and project.status == "active" and bool(session.scalar(
        select(ActiveVersionManifest.id).where(ActiveVersionManifest.project_id == project.id,
            ActiveVersionManifest.document_id == document.id, ActiveVersionManifest.document_version_id == version.id,
            ActiveVersionManifest.index_ready.is_(True)).limit(1)))
    has_history = bool(session.scalar(select(ChatRecord.id).where(ChatRecord.project_id == project.id,
        ChatRecord.document_version_id == version.id, ChatRecord.scope_mode == "document_staging",
        ChatRecord.deleted_at.is_(None)).limit(1)))
    chat_access = {"mode": "published" if published_ready else "staging" if next_stage_allowed else "history_only" if has_history else "unavailable",
        "document_version_id": version.id, "query_enabled": published_ready or next_stage_allowed,
        "reason_code": None if published_ready or next_stage_allowed else next_stage_block_reason}
    retention = retention_state(session, version.id)
    if retention and retention["expired"] and not published_ready:
        chat_access.update(mode="history_only" if has_history else "unavailable", query_enabled=False,
                           reason_code="staging_retention_expired")
    edit_mode, edit_reason = content_edit_mode(session, project, version, can_edit_content(session, project.id, context.user_id))
    if pipeline_detail:
        for step in pipeline_detail.steps:
            if step.chunking_issue:
                step.chunking_issue.can_edit_content = edit_mode != "readonly"
    overlaps, overlap_groups = chunk_overlaps(chunks)
    return KnowledgeDetailResponse(
        stations=[ExtractionStationState(station=row.station, status=row.status, confirmed_at=row.confirmed_at, confirmed_by=row.confirmed_by)
                  for row in sorted(station_rows(session, version.id).values(), key=lambda row: row.station)],
        current_station=paused_station(session, version.id),
        station_reuse=reuse_summary(session, version.id),
        overlapping_chunks=overlaps,
        overlap_group_count=overlap_groups,
        staging_retention=retention,
        document=_project_document(session, document, version, pipeline, visible_project_ids=set(context.visible_project_ids), capabilities=project_capabilities(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids))),
        version=_version_summary(version),
        pipeline=pipeline_detail,
        original_file=_original_file_metadata(project.id, document.id, version, document.title),
        document_layout=_document_layout(version, markdown_artifact.text),
        source_text=source_text,
        markdown_text=markdown_artifact.text,
        markdown_artifact_status=markdown_artifact.status,
        markdown_artifact_reason_code=markdown_artifact.reason_code,
        source_mapping_available=any(bool(chunk.source_mapping) for chunk in chunk_evidence),
        markdown_available_count=markdown_available_count,
        missing_markdown_count=missing_markdown_count,
        manual_edit_enabled=manual_edit_enabled,
        content_edit_mode=edit_mode,
        content_edit_reason=edit_reason,
        content_update=job_response(job) if (job := session.scalar(select(DocumentContentUpdate).where(
            DocumentContentUpdate.document_version_id == version.id).order_by(desc(DocumentContentUpdate.created_at)).limit(1))) else None,
        manual_edit_reason=manual_edit_reason,
        tag_edit_reason=("review_locked" if _is_review_locked(version) else "published_tag_revision_required" if version.published_at is not None or version.status in {"active", "inactive"} else None),
        active_chunk_count=len(chunks),
        chunk_artifact_status=artifact_status,
        chunk_artifact_error_code=next_stage_block_reason if artifact_status == "failed" else None,
        chunk_artifact_retry_allowed=False if artifact_status == "failed" else None,
        next_stage_allowed=next_stage_allowed,
        next_stage_block_reason=next_stage_block_reason,
        chat_access=chat_access,
        document_tags=_document_tag_details(session, version.id),
        chunks=chunk_evidence,
    )


def _manual_edit_state(session: Session, version: DocumentVersion, pipeline: PipelineRun | None, context: IdentityContext) -> tuple[bool, str | None]:
    from app.domain.embedding_attempts import attempt_block_reason
    if (stop_code := attempt_block_reason(version)):
        return False, stop_code
    if _is_review_locked(version):
        return False, "review_locked"
    if not has_project_operation(session, version.project_id, context.user_id, "edit_content"):
        return False, "permission_denied"
    at_station_two = paused_station(session, version.id) == 2
    if not at_station_two and uses_stations(session, version.id):
        return False, "station_reopen_required"
    if version.status != "submission_ready" and not at_station_two:
        return False, "version_not_editable"
    if pipeline is not None and pipeline.status in {"queued", "running", "processing"}:
        return False, "pipeline_running"
    return True, None


def _lock_manual_edit_scope(session: Session, version: DocumentVersion) -> None:
    project, document, current = lock_chunk_write_scope(session, version)
    if project is None or project.status != "active":
        raise AppError("project_archived", "Archived projects cannot edit chunks", status_code=409)
    if document is None or document.is_deleted or document.status == "deleted" or current is None:
        raise AppError("document_version_not_found", "Document version was not found", status_code=404)


def _ensure_manual_edit_allowed(session: Session, version: DocumentVersion, lock_version: int) -> None:
    _lock_manual_edit_scope(session, version)
    if version.lock_version != lock_version:
        raise AppError("stale_document_version", "Document version was changed by another request", status_code=409)
    _ensure_not_review_locked(version, "knowledge.chunk.manual_create")
    at_station_two = paused_station(session, version.id) == 2
    if not at_station_two and uses_stations(session, version.id):
        # CHG-442 STAGE442-006/009: chunks change only at station 2; go back to it first.
        raise AppError("station_reopen_required", "Return to station 2 to change chunks", status_code=409, details={"station": 2})
    if version.status != "submission_ready" and not at_station_two:
        raise AppError("document_version_not_editable", "Only a submission-ready candidate version or station 2 can be edited", status_code=409)
    pipeline = effective_pipeline(session, version.id)
    if pipeline is not None and pipeline.status in {"queued", "running", "processing"}:
        raise AppError("manual_edit_pipeline_running", "Manual chunk editing is unavailable while the pipeline is running", status_code=409)


def _active_chunks(session: Session, project_id: UUID, document_id: UUID, version_id: UUID) -> list[Chunk]:
    return list(
        session.scalars(
            select(Chunk)
            .where(Chunk.project_id == project_id, Chunk.document_id == document_id, Chunk.document_version_id == version_id, Chunk.status == "active")
            .order_by(Chunk.chunk_index, Chunk.created_at)
        )
    )


def _get_active_chunk(session: Session, project_id: UUID, document_id: UUID, version_id: UUID, chunk_id: UUID) -> Chunk:
    chunk = session.scalar(select(Chunk).where(Chunk.id == chunk_id, Chunk.project_id == project_id, Chunk.document_id == document_id, Chunk.document_version_id == version_id, Chunk.status == "active"))
    if chunk is None:
        raise AppError("chunk_not_found", "Chunk was not found", status_code=404)
    return chunk


def _delete_orphan_tags(session: Session, candidate_tag_ids: list[UUID]) -> list[UUID]:
    deleted_ids: list[UUID] = []
    for tag_id in sorted(set(candidate_tag_ids), key=str):
        tag = session.scalar(select(Tag).where(Tag.id == tag_id).with_for_update())
        if tag is None:
            continue
        still_used = session.scalar(select(exists().where(ChunkTag.tag_id == tag_id))) or session.scalar(select(exists().where(DocumentVersionTag.tag_id == tag_id)))
        if still_used:
            continue
        session.delete(tag)
        session.flush()
        deleted_ids.append(tag_id)
    return deleted_ids


def _chunk_offsets(chunk: Chunk) -> tuple[int | None, int | None]:
    if chunk.start_offset is not None and chunk.end_offset is not None:
        return chunk.start_offset, chunk.end_offset
    for mapping in chunk.source_mapping or []:
        if not isinstance(mapping, dict):
            continue
        start = mapping.get("markdown_start_offset", mapping.get("start_offset", mapping.get("start")))
        end = mapping.get("markdown_end_offset", mapping.get("end_offset", mapping.get("end")))
        if isinstance(start, int) and isinstance(end, int):
            return start, end
    return None, None


def _manual_chunk_config_snapshot(version: DocumentVersion) -> dict[str, object] | None:
    strategy = version.chunk_strategy if isinstance(version.chunk_strategy, dict) else {}
    snapshot = strategy.get("effective_chunk_config")
    if isinstance(snapshot, dict):
        return {**snapshot, **({"embedding_input_contract": strategy["embedding_input_contract"]} if strategy.get("embedding_input_contract") else {})}
    return None


def _source_anchor_rank(source_anchor: str | None) -> int:
    if not source_anchor:
        return 0
    match = re.search(r"(?:paragraph|block|chunk)-(\d+)", source_anchor)
    if match:
        return int(match.group(1))
    match = re.search(r"page-(\d+)", source_anchor)
    if match:
        return int(match.group(1)) * 10_000
    return 0


def _chunk_source_sort_key(chunk: Chunk) -> tuple[int, int, int, datetime]:
    mapping = next((item for item in (chunk.source_mapping or []) if isinstance(item, dict)), {})
    source_anchor = mapping.get("source_anchor") if isinstance(mapping.get("source_anchor"), str) else None
    anchor_rank = _source_anchor_rank(source_anchor)
    paragraph = mapping.get("paragraph") if isinstance(mapping.get("paragraph"), int) else None
    page = mapping.get("page") if isinstance(mapping.get("page"), int) else None
    source_rank = anchor_rank or paragraph or ((page or 0) * 10_000) or chunk.chunk_index
    start, _ = _chunk_offsets(chunk)
    # CHG-442 CHUNK442-002: order by position in the canonical document; chunks without offsets keep their source rank.
    return (start if start is not None else 10**12 + source_rank), source_rank, chunk.chunk_index, chunk.created_at


def _next_chunk_index(session: Session, version_id: UUID) -> int:
    max_index = session.scalar(select(func.max(Chunk.chunk_index)).where(Chunk.document_version_id == version_id))
    return (max_index or 0) + 1


def _reindex_active_chunks(session: Session, project_id: UUID, document_id: UUID, version_id: UUID) -> None:
    version_chunks = list(
        session.scalars(
            select(Chunk)
            .where(Chunk.project_id == project_id, Chunk.document_id == document_id, Chunk.document_version_id == version_id, Chunk.status == "active")
            .order_by(Chunk.chunk_index, Chunk.created_at)
        )
    )
    active_chunks = sorted([chunk for chunk in version_chunks if chunk.status == "active"], key=_chunk_source_sort_key)
    min_index = min((chunk.chunk_index for chunk in version_chunks), default=0)
    temporary_base = min(min_index, 0) - len(version_chunks) - 1_000
    for index, chunk in enumerate(version_chunks, start=1):
        chunk.chunk_index = temporary_base - index
    session.flush()
    for index, chunk in enumerate(active_chunks, start=1):
        chunk.chunk_index = index
    session.flush()


def _delete_rule_chunk_tags(session: Session, chunk_id: UUID) -> None:
    session.execute(delete(ChunkTag).where(ChunkTag.chunk_id == chunk_id, ChunkTag.source == "rule"))


def _delete_rule_document_tags(session: Session, version_id: UUID) -> None:
    session.execute(delete(DocumentVersionTag).where(DocumentVersionTag.document_version_id == version_id, DocumentVersionTag.source == "rule"))


def _normalize_tag_text(tag_text: str) -> str:
    normalized = re.sub(r"\s+", " ", tag_text).strip()
    if not normalized:
        raise AppError("tag_text_blank", "Tag text cannot be blank", status_code=422)
    return normalized[:80]


def _ensure_tag_mutable(session: Session, project: Project, version: DocumentVersion, action: str, *, lock: bool = True) -> None:
    # Same lock order as formal graph synchronization; close publish/tag races.
    # CHG-527: lock=False makes the same checks without locking, before a Tagging model call.
    locked = (lambda query: query.with_for_update()) if lock else (lambda query: query)
    current = session.scalar(locked(select(Project).where(Project.id == project.id)).execution_options(populate_existing=True))
    if current is None or current.status != "active":
        raise AppError("project_archived", "Archived projects cannot edit tags", status_code=409)
    document = session.scalar(locked(select(Document).where(Document.id == version.document_id)).execution_options(populate_existing=True))
    if document is None or document.project_id != project.id or document.is_deleted:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    session.refresh(version, with_for_update=lock or None)
    _ensure_not_review_locked(version, action)
    if version.published_at is not None or version.status in {"active", "inactive"}:
        raise AppError("published_tag_revision_required", "Published tags require a new reviewed version", status_code=409)


def _refresh_tag_preview(session: Session, project: Project, document: Document, version: DocumentVersion) -> None:
    from app.domain.extraction_pipeline import _graph_preview_artifact
    session.flush()
    version.chunk_strategy = {**(version.chunk_strategy or {}),
        "graph_tag_revision": int((version.chunk_strategy or {}).get("graph_tag_revision") or 0) + 1}
    version.chunk_strategy = {**version.chunk_strategy, "graph_preview": _graph_preview_artifact(
        session, project, document, version, _active_chunks(session, project.id, document.id, version.id))}


def _require_tag_edit_permission(session: Session, project_id: UUID, context: IdentityContext) -> None:
    require_project_operation(session, project_id, context.user_id, set(context.visible_project_ids), "edit_content", code="project_editor_required", message="Owner or Editor role is required to edit tags")


def _get_or_create_tag(session: Session, project_id: UUID, tag_text: str) -> Tag:
    return get_or_create_project_tag(session, project_id, _normalize_tag_text(tag_text))


def _attach_chunk_tag(session: Session, project_id: UUID, chunk_id: UUID, tag_text: str, source: str, actor_user_id: UUID, metadata: dict, confidence_score: float | None = None) -> None:
    tag = _get_or_create_tag(session, project_id, tag_text)
    link = session.get(ChunkTag, (chunk_id, tag.id))
    if link is None:
        session.add(ChunkTag(chunk_id=chunk_id, tag_id=tag.id, source=source, confidence_score=confidence_score, metadata_=metadata, created_by=actor_user_id, created_at=datetime.now(UTC)))
        return
    link.source = source
    link.confidence_score = confidence_score
    link.metadata_ = metadata
    link.created_by = actor_user_id


def _attach_document_tag(session: Session, project_id: UUID, version_id: UUID, tag_text: str, source: str, actor_user_id: UUID, metadata: dict, confidence_score: float | None = None) -> None:
    tag = _get_or_create_tag(session, project_id, tag_text)
    link = session.get(DocumentVersionTag, (version_id, tag.id))
    if link is None:
        session.add(DocumentVersionTag(document_version_id=version_id, tag_id=tag.id, source=source, confidence_score=confidence_score, metadata_=metadata, created_by=actor_user_id, created_at=datetime.now(UTC)))
        return
    link.source = source
    link.confidence_score = confidence_score
    link.metadata_ = metadata
    link.created_by = actor_user_id


def _mutate_chunk_tag(project_id: UUID, document_id: UUID, version_id: UUID, chunk_id: UUID, tag_text: str, source: str, request: Request, context: IdentityContext, session: Session) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    _require_tag_edit_permission(session, project.id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_tag_mutable(session, project, version, "knowledge.chunk_tag.add")
    chunk = _get_active_chunk(session, project.id, document.id, version.id, chunk_id)
    _attach_chunk_tag(session, project.id, chunk.id, tag_text, source, context.user_id, {"source": source})
    _refresh_tag_preview(session, project, document, version)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.chunk_tag.add", resource_type="chunk", resource_id=chunk.id, result="success", request_id=request.state.request_id, summary={"tag_text": _normalize_tag_text(tag_text), "source": source})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


def _mutate_document_tag(project_id: UUID, document_id: UUID, version_id: UUID, tag_text: str, source: str, request: Request, context: IdentityContext, session: Session) -> KnowledgeDetailResponse:
    project = _get_scoped_project(session, project_id, context)
    _require_tag_edit_permission(session, project.id, context)
    document, version = _scoped_document_version(session, project.id, document_id, version_id)
    _ensure_tag_mutable(session, project, version, "knowledge.document_tag.add")
    _attach_document_tag(session, project.id, version.id, tag_text, source, context.user_id, {"source": source})
    _refresh_tag_preview(session, project, document, version)
    add_audit(session, actor_user_id=context.user_id, action="knowledge.document_tag.add", resource_type="document_version", resource_id=version.id, result="success", request_id=request.state.request_id, summary={"tag_text": _normalize_tag_text(tag_text), "source": source})
    session.commit()
    return _knowledge_detail_response(session, project, document, version, context)


def _llm_tags(
    session: Session,
    project: Project,
    text: str,
    max_tags: int,
    *,
    allow_empty: bool = False,
    usage_purpose: str,
    actor_user_id: UUID,
    document_id: UUID,
    version_id: UUID,
    chunk_id: UUID | None = None,
    correlation_id: str | None = None,
    end_transaction: bool = True,
) -> tuple[object, dict]:
    """Ask the Tagging model. Returns the result and the success usage record for the caller to add once it holds its locks
    (CHG-527 D527-04: adding it earlier would take row locks in another order than graph synchronization)."""
    from app.domain.extraction_pipeline import resolve_tagging_model
    # The project's Tagging model, else the system default; fails closed without one.
    model = resolve_tagging_model(session, project)  # CHG-510 TAGM510-003
    prompt = resolve_system_prompt(session, model=model, model_type="Tagging", project_id=project.id)
    if end_transaction:
        session.commit()  # CHG-527 TAGLOCK527-001: only reads so far; hold nothing while the model answers
    usage = {"model": model, "usage_purpose": usage_purpose, "source_channel": "knowledge_detail", "project_id": project.id,
             "document_id": document_id, "document_version_id": version_id, "actor_user_id": actor_user_id, "correlation_id": correlation_id,
             "metadata": {"chunk_id": str(chunk_id)} if chunk_id else {"scope": "document"}}
    started = perf_counter()
    # CHG-529 RLRETRY529-004 / D529-06: the auto-tag buttons retry with the same settings as background tagging.
    with provider_retry(retry_policy_for(model, get_settings(), usage_purpose)) as sent:
        try:
            result = generate_knowledge_tags(text=text, model=model, max_tags=max_tags, system_prompt=prompt, allow_empty=allow_empty)
        except AppError as exc:
            record_model_usage(session, **usage, status="failed", error_code=exc.code, attempt_number=max(1, sent.attempts),
                               latency_ms=max(0, int((perf_counter() - started) * 1000)))
            session.commit()
            raise
    return result, {**usage, "status": "success", "token_usage": result.token_usage, "attempt_number": max(1, sent.attempts),
                    "latency_ms": max(0, int((perf_counter() - started) * 1000))}


def _locked_after_model_call(session: Session, usage: dict, check):
    """CHG-527 TAGLOCK527-001: lock and check again once the model answered; a refused request still records the call."""
    try:
        return check()
    except AppError:
        session.rollback()
        record_model_usage(session, **usage)
        session.commit()
        raise


def _document_tag_text(session: Session, project_id: UUID, document_id: UUID, version_id: UUID) -> str:
    """The text sent for document auto tagging, read fresh from the database (CHG-527 D527-03 compares it)."""
    chunks = session.scalars(
        select(Chunk)
        .where(Chunk.project_id == project_id, Chunk.document_id == document_id, Chunk.document_version_id == version_id, Chunk.status == "active")
        .order_by(Chunk.chunk_index, Chunk.created_at)
        .execution_options(populate_existing=True)
    )
    return "\n\n".join(chunk.content for chunk in chunks)[:12000]


def _result_tags(result) -> list[str]:
    try:
        parsed = json.loads(result.answer)
    except json.JSONDecodeError as exc:
        raise AppError("tagging_response_invalid", "Tagging response JSON is invalid", status_code=502) from exc
    if not isinstance(parsed, list):
        raise AppError("tagging_response_invalid", "Tagging response must be a JSON array", status_code=502)
    return [_normalize_tag_text(str(item)) for item in parsed if str(item).strip()]


def _tag_metadata(result) -> dict:
    return {
        "system_prompt_source": result.system_prompt_source,
        "system_prompt_version_id": str(result.system_prompt_version_id) if result.system_prompt_version_id else None,
        "system_prompt_content_hash": result.system_prompt_content_hash,
        "system_prompt_layers": result.system_prompt_layers,
        "prompt_version": result.prompt_version,
        "token_usage": result.token_usage,
    }


def _chunk_evidence(chunk: Chunk, tag_details: list[KnowledgeTagResponse], markdown_text: str | None = None) -> ApprovalChunkEvidence:
    return ApprovalChunkEvidence(
        id=chunk.id,
        chunk_index=chunk.chunk_index,
        title=chunk.title,
        content=chunk.content,
        markdown_content=chunk.markdown_content,
        display_markdown=chunk.display_markdown,
        retrieval_text=chunk.retrieval_text,
        embedding_content_hash=chunk.embedding_content_hash,
        content_type=chunk.content_type,
        heading_path=list(chunk.heading_path or []),
        heading_level=chunk.heading_level,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        sequence=chunk.sequence,
        stable_chunk_key=chunk.stable_chunk_key,
        source_mapping=normalize_source_mappings(chunk.content, chunk.source_mapping, markdown_text),
        token_count=chunk.token_count,
        confidence_score=float(chunk.confidence_score) if chunk.confidence_score is not None else None,
        lineage_id=chunk.lineage_id or chunk.id,
        parent_chunk_id=chunk.parent_chunk_id,
        revision=chunk.revision,
        change_type=chunk.change_type,
        tags=[tag.tag_text for tag in tag_details],
        tag_details=tag_details,
    )


def _project_document(
    session: Session,
    document: Document,
    version: DocumentVersion | None,
    pipeline: PipelineRun | None,
    *,
    visible_project_ids: set[UUID] | None = None,
    capabilities: dict[str, bool] | None = None,
    summary_metadata: dict | None = None,
    prefetched: "_DocumentListPrefetch | None" = None,
) -> DocumentSummary:
    metadata = summary_metadata if summary_metadata is not None else document_summary_metadata(session, document.project_id, [document.id])
    versions = prefetched.versions.get(document.id, []) if prefetched is not None else list(
        session.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document.id, DocumentVersion.project_id == document.project_id)
            .order_by(desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision), desc(DocumentVersion.created_at))
        )
    )
    effective_capabilities = dict(capabilities or {})
    if version is not None:
        from app.domain.uploads import require_extractable_source
        try:
            require_extractable_source(version.canonical_extension, http_response=document.source_type == "http_api_service")
        except AppError:
            effective_capabilities.update(can_start_extraction=False, can_reextract=False)
    return DocumentSummary(
        id=document.id,
        project_id=document.project_id,
        document_code=document.document_code,
        title=document.title,
        source_type=document.source_type,
        status=document.status,
        created_by=document.created_by,
        created_by_name=metadata["creators"].get(document.id),
        lock_version=document.lock_version,
        created_at=document.created_at,
        updated_at=document.updated_at,
        latest_version=_version_summary(version, metadata=metadata["versions"].get(version.id)) if version else None,
        versions=[_version_summary(row, metadata=metadata["versions"].get(row.id)) for row in versions],
        latest_pipeline=_pipeline_summary(pipeline) if pipeline else None,
        service_source=_service_source_summary(session, document, prefetched.connections if prefetched is not None else None),
        reference_source=_reference_source_summary(session, document, version, visible_project_ids,
            prefetched.references if prefetched is not None else None, prefetched.sources if prefetched is not None else None),
        capabilities=effective_capabilities,
        superseded_by=[{"document_id": source_id, "title": title} for source_id, title in (
            prefetched.superseded.get(document.id, []) if prefetched is not None and prefetched.superseded is not None
            else _superseded_by_one(session, document.id))],
    )


def _superseded_by_one(session: Session, document_id: UUID) -> list[tuple[UUID, str]]:
    from app.domain.chunk_references import superseded_by_map
    return superseded_by_map(session, [document_id]).get(document_id, [])


def _service_source_summary(session: Session, document: Document, connections: list[DataConnection] | None = None) -> DocumentServiceSourceSummary | None:
    if connections is None:
        connections = list(session.scalars(select(DataConnection).where(DataConnection.project_id == document.project_id)))
    for connection in connections:
        source_identity = connection.source_identity or {}
        if str(source_identity.get("document_id") or "") != str(document.id):
            continue
        location = str(source_identity.get("remote_uri") or source_identity.get("url") or source_identity.get("remote_path") or connection.name)
        file_name = str(source_identity.get("file_name") or "")
        if file_name and file_name not in location:
            location = f"{location.rstrip('/')}/{file_name}" if location else file_name
        return DocumentServiceSourceSummary(
            data_source_id=connection.id,
            service_type=connection.service_type,
            location=location,
            schedule_mode=connection.schedule_mode,
            cron_expression=connection.cron_expression,
            timezone=connection.timezone,
        )
    return None


def _reference_source_summary(session: Session, document: Document, version: DocumentVersion | None, visible_project_ids: set[UUID] | None,
    references: dict[UUID, DocumentReference] | None = None, sources: _ReferenceSources | None = None) -> DocumentReferenceSourceSummary | None:
    reference = references.get(document.id) if references is not None else session.scalar(
        select(DocumentReference)
        .where(DocumentReference.target_document_id == document.id, DocumentReference.status != "detached")
        .order_by(desc(DocumentReference.updated_at), desc(DocumentReference.created_at))
        .limit(1)
    )
    if reference is None and (
        version is None or version.source_document_id is None or version.source_version_id is None
        or version.source_document_id == document.id
    ):
        return None
    get = sources.get if sources is not None else session.get
    copied_source_document = get(Document, version.source_document_id) if reference is None and version and version.source_document_id else None
    source_project_id = reference.source_project_id if reference else copied_source_document.project_id if copied_source_document else None
    source_document_id = reference.source_document_id if reference else version.source_document_id  # type: ignore[union-attr]
    source_version_id = reference.source_version_id if reference else version.source_version_id  # type: ignore[union-attr]
    if source_project_id is None or source_document_id is None or source_version_id is None:
        return None
    source_project = get(Project, source_project_id)
    source_document = get(Document, source_document_id)
    source_version = get(DocumentVersion, source_version_id)
    latest_active = sources.latest_active.get(source_document_id) if sources is not None else session.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == source_document_id, DocumentVersion.status == "active")
        .order_by(desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision), desc(DocumentVersion.created_at))
        .limit(1)
    )
    pending_count = 0
    detected_at = None
    if reference is not None:
        if sources is not None:
            pending_count = sources.pending_events.get(reference.id, 0)
            latest_event_at = sources.latest_event_at.get(reference.id)
        else:
            pending_count = session.scalar(select(func.count()).select_from(DocumentReferenceEvent).where(DocumentReferenceEvent.reference_id == reference.id, DocumentReferenceEvent.resolved_at.is_(None))) or 0
            latest_event_at = session.scalar(select(DocumentReferenceEvent.created_at).where(DocumentReferenceEvent.reference_id == reference.id).order_by(desc(DocumentReferenceEvent.created_at)).limit(1))
        detected_at = latest_event_at or reference.last_synced_at or reference.updated_at
    has_access = source_project_id in visible_project_ids if visible_project_ids is not None else source_document is not None
    return DocumentReferenceSourceSummary(
        reference_id=reference.id if reference else None,
        source_project_id=source_project_id,
        source_document_id=source_document_id,
        source_version_id=source_version_id,
        project_name=source_project.name if source_project else (reference.source_project_name_snapshot if reference else ""),
        document_name=source_document.title if source_document else (reference.source_document_name_snapshot if reference else ""),
        snapshot_version=source_version.version_label if source_version else (version.version_label if version else ""),
        latest_active_version=latest_active.version_label if latest_active else None,
        has_access=has_access,
        status=reference.status if reference else "copied",
        detected_at=detected_at,
        pending_event_count=int(pending_count),
    )


PENDING_REVIEW_STATUSES = ("pending_manager_review", "pending_owner_review")  # CHG-452 D452-01: the cancellable review states


def _lifecycle_impact(session: Session, document: Document, requested_status: str) -> LifecycleImpactResponse:
    reference_count = session.scalar(select(func.count()).select_from(DocumentReference).where(DocumentReference.source_document_id == document.id, DocumentReference.status == "active")) or 0
    active_version_count = session.scalar(select(func.count()).select_from(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document.id, ActiveVersionManifest.index_ready.is_(True))) or 0
    requires_confirmation = requested_status in {"inactive", "deleted"} and (reference_count > 0 or active_version_count > 0)
    pending_review_count = session.scalar(select(func.count()).select_from(ApprovalRequest).where(ApprovalRequest.document_id == document.id, ApprovalRequest.status.in_(PENDING_REVIEW_STATUSES))) or 0
    return LifecycleImpactResponse(document_id=document.id, requested_status=requested_status, impacted_reference_count=reference_count, impacted_active_version_count=active_version_count, requires_confirmation=requires_confirmation, pending_review_count=pending_review_count)


def _pipeline_summary(pipeline: PipelineRun) -> PipelineSummary:
    session = Session.object_session(pipeline)
    return PipelineSummary(id=pipeline.id, status=pipeline.status, progress_percent=float(pipeline.progress_percent), current_step_name=pipeline.current_step_name, error_message=pipeline.error_message, started_at=pipeline.started_at, completed_at=pipeline.completed_at,
        execution=execution_projection(session, pipeline.id) if session else None)


def _pipeline_detail(pipeline: PipelineRun) -> PipelineRunDetail:
    steps, payloads = _pipeline_steps_with_summary_payloads(pipeline)
    steps = sorted(steps, key=lambda step: _step_order(step.step_name))
    return PipelineRunDetail(
        id=pipeline.id,
        project_id=pipeline.project_id,
        document_id=pipeline.document_id,
        document_version_id=pipeline.document_version_id,
        run_type=pipeline.run_type,
        status=pipeline.status,
        progress_percent=float(pipeline.progress_percent),
        current_step_name=pipeline.current_step_name,
        error_message=pipeline.error_message,
        started_at=pipeline.started_at,
        completed_at=pipeline.completed_at,
        steps=[_step_summary(step, payloads.get(step.id)) for step in steps],
        execution=_pipeline_summary(pipeline).execution,
    )


def _pipeline_steps_with_summary_payloads(pipeline: PipelineRun) -> tuple[list[PipelineRunStep], dict]:
    """CHG-575 PERF575-002: progress polling reads only the payload keys the step summary uses.

    A step's artifact payload can hold whole document texts; the summary needs the OCR image
    checkpoint, the error code and the chunking issue. Steps already loaded in the session keep
    their full payload; the summary reads the same keys either way.
    """
    from app.domain.ocr_image_receipts import KEY
    session = Session.object_session(pipeline)
    if session is None:
        return [], {}
    payload = PipelineRunStep.artifact_payload
    rows = session.execute(
        select(PipelineRunStep, payload[KEY], payload["execution_snapshot"][KEY], payload["error_code"], payload["chunking_issue"])
        .options(defer(PipelineRunStep.artifact_payload))
        .where(PipelineRunStep.run_id == pipeline.id))
    steps, payloads = [], {}
    for step, checkpoint_value, snapshot_checkpoint, error_code, chunking_issue in rows:
        small = {key: value for key, value in ((KEY, checkpoint_value), ("error_code", error_code),
                                               ("chunking_issue", chunking_issue)) if value is not None}
        if snapshot_checkpoint is not None:
            small["execution_snapshot"] = {KEY: snapshot_checkpoint}
        steps.append(step)
        payloads[step.id] = small
    return steps, payloads


def _step_summary(step: PipelineRunStep, payload: dict | None = None) -> PipelineStepSummary:
    from app.domain.ocr_image_receipts import checkpoint
    from app.domain.ocr_token_settings import from_snapshot
    from app.db.models import AIModelUsageEvent
    from app.domain.ocr_presentation import ocr_call_state
    if payload is None:
        payload = step.artifact_payload or {}
    receipt = checkpoint(payload)
    session = Session.object_session(step)
    configured = {}
    paid = False
    run = None
    if step.step_name == "ocr_extract" and session is not None:
        run = session.get(PipelineRun, step.run_id)
        # PERF575-002: only the OCR snapshot, not the whole layout and text in chunk_strategy.
        configured = (session.scalar(select(DocumentVersion.chunk_strategy["ocr_snapshot"])
                                     .where(DocumentVersion.id == run.document_version_id)) or {}) if run else {}
        paid = session.scalar(select(AIModelUsageEvent.id).where(
            AIModelUsageEvent.pipeline_step_id == step.id, AIModelUsageEvent.attempted.is_(True),
            AIModelUsageEvent.metadata_["physical_page"].astext.is_not(None)).limit(1)) is not None
    if step.step_name == "ocr_extract" and configured.get("pdf_input_mode") == "native_pdf":
        return _native_step_summary(step, configured, run, session, payload)
    mode = bool(receipt) or configured.get("pdf_input_mode") == "page_images"
    error_code = receipt.get("error_code") or (payload.get("error_code") if step.status == "failed" else None)
    if not error_code and step.status == "failed" and session is not None:
        error_code = session.scalar(select(AIModelUsageEvent.error_code).where(
            AIModelUsageEvent.pipeline_step_id == step.id, AIModelUsageEvent.status == "failed")
            .order_by(AIModelUsageEvent.created_at.desc()).limit(1))
    call_state = ocr_call_state(has_intent=bool(receipt.get("intent")),
        step_status=step.status, pipeline_status=run.status if run else None,
        claim_token=step.claim_token, lease_expires_at=step.lease_expires_at) if mode else None
    if not error_code and call_state == "unconfirmed":
        error_code = "ocr_image_provider_result_unknown"
    tokens = None
    if step.step_name == "ocr_extract" and error_code != "unsupported_upload_type":
        try:
            tokens = from_snapshot(configured)
        except AppError:
            error_code = "ocr_token_settings_invalid"
    used = None
    if tokens is not None:
        if receipt:
            known = receipt.get("usage_confirmed") is True and (not receipt.get("intent") or receipt["intent"].get("usage_recorded") is True)
            value = receipt.get("confirmed_output_tokens")
            if known and type(value) is int and value >= 0:
                used = value
        elif not paid:
            used = 0
    retry_allowed = (step.status == "failed" and step.retry_count < 3 and not paid and not receipt.get("pages") and not receipt.get("intent")) if mode else None
    if error_code == "unsupported_upload_type":
        retry_allowed = False
    from app.domain.embedding_capacity import CHUNKING_ERROR_CODES
    issue = payload.get("chunking_issue") if step.status == "failed" else None
    if isinstance(issue, dict) and issue.get("code") in CHUNKING_ERROR_CODES:
        error_code, retry_allowed = issue["code"], False
    else:
        issue = None
    return PipelineStepSummary(
        id=step.id, step_name=step.step_name, status=step.status,
        progress_percent=float(step.progress_percent), progress_message=step.progress_message,
        retry_count=step.retry_count, output_artifact_ref=step.output_artifact_ref,
        started_at=step.started_at, completed_at=step.completed_at, error_message=step.error_message,
        input_mode="page_images" if mode else None,
        ocr_call_state=call_state,
        processed_pages=len(receipt.get("pages", {})) if receipt else None,
        total_pages=receipt.get("total_pages") if receipt else None,
        error_code=error_code, retry_allowed=retry_allowed,
        page_output_token_limit=tokens.page if tokens else None,
        document_output_token_limit=tokens.document if tokens else None,
        confirmed_output_tokens=used,
        remaining_output_tokens=max(0, tokens.document - used) if tokens and used is not None else None,
        chunking_issue=issue,
    )


def _native_step_summary(step, configured, run, session, payload=None) -> PipelineStepSummary:
    """Project durable native receipts without inventing page counts or known usage."""
    from app.db.models import AIModelUsageEvent, OCRDocumentReceipt
    from app.domain.ocr_token_settings import native_from_snapshot
    from app.domain.ocr_presentation import ocr_call_state

    receipt = session.scalar(select(OCRDocumentReceipt).where(OCRDocumentReceipt.step_id == step.id)
        .order_by(OCRDocumentReceipt.created_at.desc()).limit(1)) if session else None
    error_code = ((step.artifact_payload or {}) if payload is None else payload).get("error_code") if step.status == "failed" else None
    paid = bool(session and session.scalar(select(AIModelUsageEvent.id).where(
        AIModelUsageEvent.pipeline_step_id == step.id, AIModelUsageEvent.attempted.is_(True)).limit(1)))
    bound = not receipt or bool(run and receipt.run_id == run.id and receipt.document_version_id == run.document_version_id)
    if not bound:
        error_code = "ocr_document_receipt_conflict"
    elif receipt and receipt.error_code:
        error_code = receipt.error_code
    tokens = None
    try:
        tokens = native_from_snapshot(configured)
    except AppError:
        error_code = "ocr_token_settings_invalid"
    pending = bool(receipt and receipt.status in {"intent", "unknown"})
    call_state = "unconfirmed" if not bound or (receipt and receipt.status == "unknown") else ocr_call_state(
        has_intent=pending, step_status=step.status, pipeline_status=run.status if run else None,
        claim_token=step.claim_token, lease_expires_at=step.lease_expires_at)
    if not error_code and call_state == "unconfirmed":
        error_code = "ocr_document_provider_result_unknown"
    used = None
    if bound and receipt:
        output = (receipt.usage or {}).get("output_tokens")
        if receipt.usage_event_id and type(output) is int and output >= 0:
            used = output
        elif receipt.attempted is False and not pending:
            used = 0
    elif bound and not paid:
        used = 0
    attempted = bool(receipt and receipt.attempted is not False)
    retry_allowed = bool(step.status == "failed" and step.retry_count < 3 and bound
        and not paid and not attempted and not pending)
    return PipelineStepSummary(
        id=step.id, step_name=step.step_name, status=step.status,
        progress_percent=float(step.progress_percent), progress_message=step.progress_message,
        retry_count=step.retry_count, output_artifact_ref=step.output_artifact_ref,
        started_at=step.started_at, completed_at=step.completed_at, error_message=step.error_message,
        input_mode="native_pdf", ocr_call_state=call_state, processed_pages=None, total_pages=None,
        page_map_status="unknown", source_precision="document",
        request_output_token_limit=tokens.request if tokens else None,
        document_output_token_limit=tokens.document if tokens else None,
        confirmed_output_tokens=used,
        remaining_output_tokens=max(0, tokens.document - used) if tokens and used is not None else None,
        error_code=error_code, retry_allowed=retry_allowed,
    )


def _step_order(step_name: str) -> int:
    order = [
        "upload_received",
        "parse_document",
        "ocr_extract",
        "split_paragraphs",
        "chunk_knowledge",
        "generate_markdown",
        "auto_tag",
        "build_embeddings",
        "build_staging_index",
        "build_graph_preview",
        "prepare_submission",
        "manager_review",
        "owner_review",
        "publish",
        "production_index",
        "graph_sync",
    ]
    return order.index(step_name) if step_name in order else len(order)


def _scoped_document_version_pipeline(session: Session, project_id: UUID, document_id: UUID, version_id: UUID, pipeline_id: UUID) -> tuple[Document, DocumentVersion, PipelineRun]:
    document = session.get(Document, document_id)
    version = session.get(DocumentVersion, version_id)
    pipeline = session.get(PipelineRun, pipeline_id)
    if (
        document is None
        or version is None
        or pipeline is None
        or document.project_id != project_id
        or version.project_id != project_id
        or pipeline.project_id != project_id
        or version.document_id != document.id
        or pipeline.document_id != document.id
        or pipeline.document_version_id != version.id
    ):
        raise AppError("pipeline_not_found", "Pipeline was not found", status_code=404)
    return document, version, pipeline


def _optional_uuid(value: str | None) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(value)
    except ValueError as exc:
        raise AppError("invalid_ocr_model", "OCR model id must be a UUID", status_code=422) from exc
