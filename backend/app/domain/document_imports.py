from __future__ import annotations

import re
import codecs
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import Session, defer

from app.core.config import Settings
from app.core.errors import AppError
from app.domain.queued_extraction import hidden_cancelled_run
from app.db.models import AIModel, Document, DocumentContentState, DocumentVersion, OutboxEvent, PipelineRun, Project
from app.domain.document_names import MAX_DOCUMENT_TITLE_LENGTH, ensure_title_available
from app.domain.extraction_pipeline import ensure_no_active_pipeline, initialize_pipeline_steps
from app.domain.document_codes import allocate_document_code
from app.domain.uploads import build_storage_identity, build_storage_key, sanitize_original_filename, validate_source_extension, require_extractable_source
from app.domain.upload_content import UploadContent, as_content
from app.domain.system_parameter_store import intake_settings


@dataclass(frozen=True)
class UploadedFilePayload:
    filename: str
    content_type: str | None
    content: bytes | UploadContent

    @property
    def source(self) -> UploadContent:
        return as_content(self.content)


@dataclass(frozen=True)
class StoredObject:
    bucket: str
    key: str
    etag: str | None = None


class ObjectStorage:
    def put_object(self, *, bucket: str, key: str, body: bytes | UploadContent, content_type: str | None) -> StoredObject:  # pragma: no cover - protocol
        raise NotImplementedError


def validate_file_payload(file: UploadedFilePayload, settings: Settings, *, http_response: bool = False) -> tuple[str, str]:
    original_name = sanitize_original_filename(file.filename)
    if not file.source.size:
        raise AppError("empty_upload_file", "Uploaded file is empty", status_code=422)
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if file.source.size > max_bytes:
        raise AppError("upload_too_large", f"Uploaded file exceeds {settings.max_upload_size_mb} MB", status_code=413)
    try:
        validate_source_extension(original_name, http_response=http_response)
        identity = build_storage_identity(file.content, original_name)
    except ValueError as exc:
        raise AppError("unsupported_upload_type", "Uploaded file type is not supported", status_code=422) from exc
    _validate_magic(file.content, identity.canonical_extension, file.content_type)
    return original_name, identity.canonical_extension


def _validate_magic(content: bytes | UploadContent, extension: str, content_type: str | None = None) -> None:
    source = as_content(content)
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    allowed_mimes = {"", "application/octet-stream", "binary/octet-stream", "text/plain"}
    by_extension = {".pdf": {"application/pdf"}, ".txt": set(), ".md": {"text/markdown", "text/x-markdown"}, ".csv": {"text/csv", "application/csv"}, ".json": {"application/json", "text/json"}}
    if mime not in allowed_mimes | by_extension.get(extension, set()):
        raise AppError("invalid_file_signature", "File content type does not match the supported document format", status_code=422)
    if extension == ".pdf" and not source.prefix(4).startswith(b"%PDF"):
        raise AppError("invalid_file_signature", "PDF file signature is invalid", status_code=422)
    if extension in {".txt", ".md", ".csv", ".json"}:
        prefix = source.prefix(512).lstrip(b"\xef\xbb\xbf \r\n\t").lower()
        if prefix.startswith((b"pk\x03\x04", b"\xd0\xcf\x11\xe0", b"%pdf", b"\x89png", b"\xff\xd8\xff", b"gif87a", b"gif89a", b"<!doctype html", b"<html")):
            raise AppError("invalid_file_signature", "Text document contains an unsupported file format", status_code=422)
        decoder = codecs.getincrementaldecoder("utf-8")()
        try:
            for block in source.chunks():
                if b"\x00" in block:
                    raise AppError("invalid_file_signature", "Text document contains binary data", status_code=422)
                decoder.decode(block)
            decoder.decode(b"", final=True)
        except UnicodeDecodeError as exc:
            raise AppError("invalid_file_signature", "Text file must be UTF-8 compatible", status_code=422) from exc


def resolve_ocr_model(session: Session, project: Project, requested_ocr_model_id: UUID | None) -> AIModel:
    if requested_ocr_model_id is not None:
        model = session.get(AIModel, requested_ocr_model_id)
        if model is None or not model.is_active or model.deleted_at is not None or model.model_type != "OCR":
            raise AppError("invalid_ocr_model", "An active OCR model is required", status_code=422)
        return _require_ocr_model_credential(model)
    if project.ocr_model_id is not None:
        model = session.get(AIModel, project.ocr_model_id)
        if model is not None and model.is_active and model.deleted_at is None and model.model_type == "OCR":
            return _require_ocr_model_credential(model)
    model = session.scalar(select(AIModel).where(AIModel.model_type == "OCR", AIModel.is_active.is_(True), AIModel.is_default.is_(True), AIModel.deleted_at.is_(None)))
    if model is None or model.deleted_at is not None:
        raise AppError("ocr_model_required", "A default OCR model is not configured", status_code=422)
    return _require_ocr_model_credential(model)


def _require_ocr_model_credential(model: AIModel) -> AIModel:
    from app.domain.ocr_capabilities import require_native_capabilities
    require_native_capabilities(model)
    if model.provider.strip().lower() in {"openai", "gemini", "google", "claude", "anthropic"} and not model.api_key_configured:
        raise AppError(
            "ocr_model_credential_required",
            "The selected remote OCR model requires a configured credential",
            status_code=409,
        )
    return model


def ocr_execution_snapshot(model: AIModel | None, *, force_ocr: bool, canonical_extension: str | None = None,
                           settings: Settings | None = None, session: Session | None = None) -> dict[str, object]:
    if (canonical_extension or "").lower() != ".pdf":
        return {"input_mode": "direct_text", "force_ocr": False, "retry_count": 0}
    if model is None or session is None:
        raise AppError("ocr_model_required", "A native PDF model is required", status_code=422)
    from app.domain.ocr_capabilities import require_native_capabilities
    from app.domain.ocr_token_settings import load_native_settings
    from app.domain.file_processing_settings import load_policy
    profile = require_native_capabilities(model)
    policy = load_policy(session)
    timeout = (policy.settings.document_processing_timeout_seconds if policy.schema_version == 2
               else policy.settings.pdf_parser_timeout_seconds)
    config = model.config or {}
    configured = config.get("timeout_seconds", config.get("timeout", timeout))
    if type(configured) is not int or configured < 1:
        raise AppError("ocr_timeout_config_invalid", "Document timeout must be positive", status_code=422)
    return {"model_id": str(model.id), "config_version": model.config_version,
            "provider": model.provider, "pdf_input_mode": "native_pdf", "input_mode": "native_pdf",
            "retry_count": 0, "force_ocr": True, "ocr_document_timeout_seconds": min(timeout, configured, (settings or Settings()).ocr_document_timeout_seconds),
            "native_pdf": profile.profile, **load_native_settings(session).snapshot()}


def source_text_snapshot(file: UploadedFilePayload, extension: str) -> str | None:
    if extension not in {".txt", ".md", ".csv", ".json"} or not isinstance(file.content, bytes):
        return None
    try:
        text = file.content.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if text.strip() else None


def _source_text_metadata(file: UploadedFilePayload, extension: str, snapshot: str | None) -> dict[str, object]:
    if snapshot:
        return {"source_text": snapshot, "source_text_origin": "uploaded_file_utf8"}
    if extension in {".txt", ".md", ".csv", ".json"} and isinstance(file.content, UploadContent):
        decoder = codecs.getincrementaldecoder("utf-8")()
        nonblank = False
        try:
            for block in file.source.chunks():
                nonblank = bool(decoder.decode(block).strip()) or nonblank
            nonblank = bool(decoder.decode(b"", final=True).strip()) or nonblank
        except UnicodeDecodeError:
            return {}  # Legacy invalid-tail behavior: no source-text snapshot.
        if nonblank:
            return {"source_text_object": {"version": 1, "encoding": "utf-8", "sha256": file.source.sha256}}
    return {}


def create_uploaded_document(
    *,
    session: Session,
    settings: Settings,
    storage: ObjectStorage,
    project: Project,
    actor_user_id: UUID,
    file: UploadedFilePayload,
    requested_ocr_model_id: UUID | None,
    force_ocr: bool,
    start_extraction: bool,
    visible_project_ids: set[UUID] | None = None,
) -> tuple[Document, DocumentVersion, PipelineRun | None]:
    if not getattr(settings, "_intake_snapshot", False):
        settings = intake_settings(session, settings)
    original_name, _ = validate_file_payload(file, settings)
    title = _title_from_filename(original_name)
    key = ensure_title_available(session, title, visible_project_ids=visible_project_ids)
    identity = build_storage_identity(file.content, original_name)
    force_ocr = identity.canonical_extension == ".pdf"
    source_text = source_text_snapshot(file, identity.canonical_extension)
    ocr_model = resolve_ocr_model(session, project, requested_ocr_model_id) if identity.canonical_extension == ".pdf" else None
    ocr_snapshot = ocr_execution_snapshot(ocr_model, force_ocr=force_ocr, canonical_extension=identity.canonical_extension, settings=settings, session=session)
    now = datetime.now(UTC)
    document_id = uuid4()
    version_id = uuid4()
    document = Document(
        id=document_id,
        project_id=project.id,
        document_code=_next_document_code(session, project.id),
        title=title,
        title_key=key,
        source_type="file_upload",
        status="inactive",
        is_deleted=False,
        created_by=actor_user_id,
        lock_version=1,
        created_at=now,
        updated_at=now,
    )
    storage_key = build_storage_key(str(project.id), str(document_id), str(version_id), identity)
    stored = storage.put_object(bucket=settings.s3_bucket, key=storage_key, body=file.content, content_type=file.content_type)
    version = DocumentVersion(
        id=version_id,
        project_id=project.id,
        document_id=document_id,
        version_major=1,
        extraction_revision=0,
        version_label="v1.0",
        status="ready_for_extraction",
        original_file_name=original_name,
        canonical_extension=identity.canonical_extension,
        mime_type=file.content_type,
        file_size=file.source.size,
        content_sha256=identity.content_sha256,
        storage_name_salt=identity.storage_name_salt,
        storage_name_hash=identity.storage_name_hash,
        storage_bucket=stored.bucket,
        storage_key=stored.key,
        storage_etag=stored.etag,
        uploaded_at=now,
        original_snapshot_uri=f"s3://{stored.bucket}/{stored.key}",
        ocr_model_id=(ocr_model.id if ocr_model else None),
        ocr_config_version=(ocr_model.config_version if ocr_model else None),
        chunk_strategy={
            "source": "project_default",
            "version_created_by": str(actor_user_id),
            "force_ocr": force_ocr,
            "adapter_source": "live-only-required",
            "ocr_snapshot": ocr_snapshot,
            **_source_text_metadata(file, identity.canonical_extension, source_text),
        },
        embedding_model_id=project.embedding_model_id,
        llm_model_id=project.llm_model_id,
        lock_version=1,
        created_at=now,
        updated_at=now,
    )
    session.add_all([document, version])
    session.flush()
    pipeline = None
    if start_extraction:
        pipeline = start_document_extraction(
            session=session,
            settings=settings,
            project=project,
            document=document,
            version=version,
            actor_user_id=actor_user_id,
            requested_ocr_model_id=requested_ocr_model_id,
            force_ocr=force_ocr,
        )
    return document, version, pipeline


def create_updated_file_version(
    *,
    session: Session,
    settings: Settings,
    storage: ObjectStorage,
    project: Project,
    document: Document,
    actor_user_id: UUID,
    file: UploadedFilePayload,
    requested_ocr_model_id: UUID | None,
    force_ocr: bool,
) -> tuple[DocumentVersion, PipelineRun | None, bool]:
    if document.project_id != project.id or document.source_type != "file_upload":
        raise AppError("document_update_not_supported", "Only uploaded files can be updated with a replacement file", status_code=409)
    if not getattr(settings, "_intake_snapshot", False):
        settings = intake_settings(session, settings)
    original_name, _ = validate_file_payload(file, settings)
    identity = build_storage_identity(file.content, original_name)
    latest = _latest_document_version(session, document.id)
    if latest is not None and latest.content_sha256 == identity.content_sha256:
        return latest, None, True
    working = session.scalar(
        select(DocumentVersion.id)
        .where(
            DocumentVersion.document_id == document.id,
            DocumentVersion.status.in_(("quarantine", "queued", "processing", "awaiting_confirmation", "submission_ready", "pending_manager_review", "pending_owner_review", "approved")),
        )
        .limit(1)
    )
    if working is not None:
        raise AppError("document_update_working_version_exists", "A working version already exists for this document", status_code=409)
    force_ocr = identity.canonical_extension == ".pdf"
    source_text = source_text_snapshot(file, identity.canonical_extension)
    ocr_model = resolve_ocr_model(session, project, requested_ocr_model_id) if identity.canonical_extension == ".pdf" else None
    ocr_snapshot = ocr_execution_snapshot(ocr_model, force_ocr=force_ocr, canonical_extension=identity.canonical_extension, settings=settings, session=session)
    now = datetime.now(UTC)
    major = (latest.version_major if latest else 0) + 1
    version_id = uuid4()
    storage_key = build_storage_key(str(project.id), str(document.id), str(version_id), identity)
    stored = storage.put_object(bucket=settings.s3_bucket, key=storage_key, body=file.content, content_type=file.content_type)
    version = DocumentVersion(
        id=version_id,
        project_id=project.id,
        document_id=document.id,
        version_major=major,
        extraction_revision=0,
        version_label=f"v{major}.0",
        status="ready_for_extraction",
        original_file_name=original_name,
        canonical_extension=identity.canonical_extension,
        mime_type=file.content_type,
        file_size=file.source.size,
        content_sha256=identity.content_sha256,
        storage_name_salt=identity.storage_name_salt,
        storage_name_hash=identity.storage_name_hash,
        storage_bucket=stored.bucket,
        storage_key=stored.key,
        storage_etag=stored.etag,
        uploaded_at=now,
        original_snapshot_uri=f"s3://{stored.bucket}/{stored.key}",
        ocr_model_id=(ocr_model.id if ocr_model else None),
        ocr_config_version=(ocr_model.config_version if ocr_model else None),
        chunk_strategy={
            "source": "file_update",
            "version_created_by": str(actor_user_id),
            "previous_version_id": str(latest.id) if latest else None,
            "force_ocr": force_ocr,
            "adapter_source": "live-only-required",
            "ocr_snapshot": ocr_snapshot,
            **_source_text_metadata(file, identity.canonical_extension, source_text),
        },
        embedding_model_id=project.embedding_model_id,
        llm_model_id=project.llm_model_id,
        lock_version=1,
        created_at=now,
        updated_at=now,
    )
    document.updated_at = now
    session.add(version)
    session.flush()
    pipeline = start_document_extraction(
        session=session,
        settings=settings,
        project=project,
        document=document,
        version=version,
        actor_user_id=actor_user_id,
        requested_ocr_model_id=requested_ocr_model_id,
        force_ocr=force_ocr,
    )
    return version, pipeline, False


def start_document_extraction(
    *,
    session: Session,
    settings: Settings,
    project: Project,
    document: Document,
    version: DocumentVersion,
    actor_user_id: UUID,
    requested_ocr_model_id: UUID | None,
    force_ocr: bool,
) -> PipelineRun:
    from app.domain.embedding_attempts import require_no_pending_embedding_attempt
    require_no_pending_embedding_attempt(version)
    require_extractable_source(version.canonical_extension, http_response=document.source_type == "http_api_service")
    force_ocr = (version.canonical_extension or "").lower() == ".pdf"
    if version.status not in {"draft", "ready_for_extraction"}:
        raise AppError("document_version_not_ready", "Document version is not ready for extraction", status_code=409)
    ensure_no_active_pipeline(session, version.id)
    ocr_model = resolve_ocr_model(session, project, requested_ocr_model_id) if (version.canonical_extension or "").lower() == ".pdf" else None
    ocr_snapshot = ocr_execution_snapshot(ocr_model, force_ocr=force_ocr, canonical_extension=version.canonical_extension, settings=settings, session=session)
    if not version.storage_bucket or not version.storage_key:
        raise AppError("document_source_unavailable", "Document source object is unavailable", status_code=409)
    now = datetime.now(UTC)
    version.status = "queued"
    version.ocr_model_id = (ocr_model.id if ocr_model else None)
    version.ocr_config_version = (ocr_model.config_version if ocr_model else None)
    version.chunk_strategy = {**(version.chunk_strategy or {}), "force_ocr": force_ocr, "adapter_source": "live-only-required", "ocr_snapshot": ocr_snapshot}
    version.updated_at = now
    pipeline = PipelineRun(
        id=uuid4(),
        project_id=project.id,
        document_id=document.id,
        document_version_id=version.id,
        project_generation=project.work_generation,
        run_type="document_extraction",
        status="queued",
        progress_percent=0,
        current_step_name=None,
        triggered_by=actor_user_id,
        created_at=now,
    )
    session.add(pipeline)
    session.flush()
    initialize_pipeline_steps(session, pipeline, ocr_model_id=(ocr_model.id if ocr_model else None), ocr_name=(ocr_model.name if ocr_model else "Direct text"), force_ocr=force_ocr)
    session.flush()
    enqueue_outbox(session, project=project, topic="document.extraction.requested", aggregate_type="pipeline_run", aggregate_id=pipeline.id, payload={"pipeline_run_id": str(pipeline.id)})
    return pipeline


def create_reextraction_revision(
    *,
    session: Session,
    settings: Settings,
    project: Project,
    document_id: UUID,
    source_version_id: UUID,
    source_content_sha256: str,
    document_lock_version: int,
    actor_user_id: UUID,
    requested_ocr_model_id: UUID | None,
    force_ocr: bool,
) -> tuple[Document, DocumentVersion, PipelineRun]:
    document = session.scalar(
        select(Document).where(Document.id == document_id, Document.project_id == project.id).with_for_update()
    )
    if document is None or document.is_deleted:
        raise AppError("document_not_found", "Document was not found", status_code=404)
    if document.lock_version != document_lock_version:
        raise AppError("stale_document_version", "Document was changed by another request", status_code=409)
    source = session.get(DocumentVersion, source_version_id)
    if source is None or source.document_id != document.id or source.project_id != project.id:
        raise AppError("document_version_not_found", "Source document version was not found", status_code=404)
    if not source.content_sha256 or source.content_sha256.lower() != source_content_sha256.lower():
        raise AppError("source_fingerprint_conflict", "Source content changed; reload before re-extraction", status_code=409)
    require_extractable_source(source.canonical_extension, http_response=document.source_type == "http_api_service")
    force_ocr = (source.canonical_extension or "").lower() == ".pdf"
    if source.status not in {"active", "inactive", "submission_ready", "approved"}:
        raise AppError("reextraction_source_not_ready", "Source version is not eligible for re-extraction", status_code=409)
    existing_work = session.scalar(
        select(DocumentVersion.id)
        .where(
            DocumentVersion.document_id == document.id,
            DocumentVersion.status.in_(("quarantine", "queued", "processing", "awaiting_confirmation", "pending_manager_review", "pending_owner_review")),
        )
        .limit(1)
    )
    if existing_work is not None:
        raise AppError("document_reextraction_in_progress", "A working version already exists for this document", status_code=409)
    revision = int(
        session.scalar(
            select(func.coalesce(func.max(DocumentVersion.extraction_revision), -1)).where(
                DocumentVersion.document_id == document.id,
                DocumentVersion.version_major == source.version_major,
            )
        )
        or 0
    ) + 1
    now = datetime.now(UTC)
    version = DocumentVersion(
        id=uuid4(),
        project_id=project.id,
        document_id=document.id,
        version_major=source.version_major,
        extraction_revision=revision,
        version_label=f"v{source.version_major}.{revision}",
        status="ready_for_extraction",
        original_file_name=source.original_file_name,
        canonical_extension=source.canonical_extension,
        mime_type=source.mime_type,
        file_size=source.file_size,
        content_sha256=source.content_sha256,
        storage_name_salt=source.storage_name_salt,
        storage_name_hash=source.storage_name_hash,
        storage_bucket=source.storage_bucket,
        storage_key=source.storage_key,
        storage_etag=source.storage_etag,
        uploaded_at=source.uploaded_at,
        original_snapshot_uri=source.original_snapshot_uri,
        chunk_strategy={
            **(source.chunk_strategy or {}),
            "source": "same_source_reextraction",
            "version_created_by": str(actor_user_id),
            "source_version_id": str(source.id),
        },
        embedding_model_id=project.embedding_model_id or source.embedding_model_id,
        embedding_profile_id=source.embedding_profile_id,
        llm_model_id=project.llm_model_id or source.llm_model_id,
        source_document_id=document.id,
        source_version_id=source.id,
        source_snapshot_created_at=now,
        lock_version=1,
        created_at=now,
        updated_at=now,
    )
    session.add(version)
    session.flush()
    document.lock_version += 1
    document.updated_at = now
    version.chunk_strategy = {key: value for key, value in (version.chunk_strategy or {}).items() if key != "embedding_input_contract"}
    corrected = session.get(DocumentContentState,source.id)
    if corrected is None and not force_ocr:
        from app.domain.markdown_artifacts import resolve_markdown_artifact
        from app.domain.content_diff import text_digest
        canonical = resolve_markdown_artifact(session, source, require_fingerprint=True)
        if canonical.text is not None:
            corrected = DocumentContentState(document_version_id=source.id, project_id=source.project_id,
                document_id=source.document_id, current_markdown=canonical.text, current_sha256=text_digest(canonical.text),
                content_revision=1, original_artifact={"version_id":str(source.id), "sha256":text_digest(canonical.text)})
    if corrected is not None and not force_ocr:
        from app.domain.content_diff import text_digest
        if corrected.project_id != project.id or corrected.document_id != document.id or text_digest(corrected.current_markdown) != corrected.current_sha256:
            raise AppError("source_fingerprint_conflict","Corrected canonical source is invalid",status_code=409)
        session.add(DocumentContentState(document_version_id=version.id,project_id=project.id,document_id=document.id,
            current_markdown=corrected.current_markdown,current_sha256=corrected.current_sha256,content_revision=corrected.content_revision,
            original_artifact=dict(corrected.original_artifact),updated_by=actor_user_id,updated_at=now))
    pipeline = start_document_extraction(
        session=session,
        settings=settings,
        project=project,
        document=document,
        version=version,
        actor_user_id=actor_user_id,
        requested_ocr_model_id=requested_ocr_model_id,
        force_ocr=force_ocr,
    )
    return document, version, pipeline




def enqueue_outbox(session: Session, *, project: Project, topic: str, aggregate_type: str, aggregate_id: UUID, payload: dict[str, str]) -> OutboxEvent:
    event = OutboxEvent(
        id=uuid4(),
        topic=topic,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        project_id=project.id,
        project_generation=project.work_generation,
        payload={**payload, "project_id": str(project.id), "project_generation": project.work_generation},
        status="pending",
        attempts=0,
        available_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
    )
    session.add(event)
    return event


def _next_document_code(session: Session, project_id: UUID) -> str:
    return allocate_document_code(session, project_id)


def _title_from_filename(filename: str) -> str:
    title = re.sub(r"\.[^.]+$", "", filename).strip() or filename
    return title[:MAX_DOCUMENT_TITLE_LENGTH].strip() or title[:MAX_DOCUMENT_TITLE_LENGTH]


@dataclass(frozen=True)
class DocumentListPosition:
    """Keyset position after a document in list order (updated_at newest first, title, id)."""

    updated_at: datetime
    title: str
    document_id: UUID


def latest_versions(
    session: Session,
    project_id: UUID,
    *,
    after: DocumentListPosition | None = None,
    limit: int | None = None,
) -> list[tuple[Document, DocumentVersion | None, PipelineRun | None]]:
    statement = select(Document).where(Document.project_id == project_id, Document.is_deleted.is_(False))
    if after is not None:
        # OPT424-016: keyset over (updated_at DESC, title ASC, id ASC) for the paged list.
        statement = statement.where(or_(
            Document.updated_at < after.updated_at,
            and_(Document.updated_at == after.updated_at, or_(
                Document.title > after.title,
                and_(Document.title == after.title, Document.id > after.document_id),
            )),
        ))
    statement = statement.order_by(desc(Document.updated_at), Document.title, Document.id)
    if limit is not None:
        statement = statement.limit(limit)
    documents = list(session.scalars(statement))
    if not documents:
        return []
    # One DISTINCT ON query per relation instead of two queries per document.
    versions = {version.document_id: version for version in session.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id.in_([document.id for document in documents]),
            DocumentVersion.chunk_strategy["content_update_cancelled"].astext.is_distinct_from("true"))
        .options(defer(DocumentVersion.chunk_strategy))  # CHG-575 PERF575-007
        .distinct(DocumentVersion.document_id)
        .order_by(DocumentVersion.document_id, desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision)))}
    pipelines = {pipeline.document_version_id: pipeline for pipeline in session.scalars(
        select(PipelineRun).where(PipelineRun.document_version_id.in_([version.id for version in versions.values()]),
            ~hidden_cancelled_run())
        .distinct(PipelineRun.document_version_id)
        .order_by(PipelineRun.document_version_id, desc(PipelineRun.created_at)))} if versions else {}
    rows: list[tuple[Document, DocumentVersion | None, PipelineRun | None]] = []
    for document in documents:
        version = versions.get(document.id)
        rows.append((document, version, pipelines.get(version.id) if version is not None else None))
    return rows


def _latest_document_version(session: Session, document_id: UUID) -> DocumentVersion | None:
    return session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == document_id,
        DocumentVersion.chunk_strategy["content_update_cancelled"].astext.is_distinct_from("true"))
        .order_by(desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision), desc(DocumentVersion.created_at)).limit(1))
