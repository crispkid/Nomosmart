"""Response assembly shared by the document and approval routes (one definition per response shape)."""
from __future__ import annotations

from pathlib import PurePath
from uuid import UUID

from app.api.schemas import DocumentVersionSummary, OriginalFileViewerMetadata
from app.db.models import DocumentVersion


def version_summary(version: DocumentVersion, *, metadata: dict | None = None) -> DocumentVersionSummary:
    """The version summary of the document list and the approval views; ``metadata`` adds the list-only fields."""
    return DocumentVersionSummary(
        id=version.id,
        **(metadata or {}),
        version_label=version.version_label,
        status=version.status,
        original_file_name=version.original_file_name,
        canonical_extension=version.canonical_extension,
        mime_type=version.mime_type,
        file_size=version.file_size,
        ocr_model_id=version.ocr_model_id,
        ocr_config_version=version.ocr_config_version,
        lock_version=version.lock_version,
        created_at=version.created_at,
        updated_at=version.updated_at,
    )


def original_file_metadata(project_id: UUID, document_id: UUID, version: DocumentVersion, document_title: str, *,
                           mime_type: str | None) -> OriginalFileViewerMetadata:
    """Original-file viewer metadata of the knowledge and approval views; the caller chooses the MIME type shown."""
    extension = (version.canonical_extension or "").lower()
    base = f"/projects/{project_id}/documents/{document_id}/versions/{version.id}"
    original_url = f"{base}/original-file" if version.storage_bucket and version.storage_key else None
    viewer_type = "download_only" if original_url else "unsupported"
    preview_status = "unavailable"
    preview_error_code = None
    markdown_source_mode = "pipeline_markdown"

    if extension == ".pdf":
        preview_error_code = "direct_pdf_viewer_disabled"
    elif extension in {".doc", ".docx"}:
        preview_error_code = "direct_office_viewer_disabled"
    elif extension in {".txt", ".csv", ".json"}:
        preview_error_code = None if original_url else "original_file_missing"
    elif extension in {".md", ".markdown"}:
        viewer_type = "markdown"
        preview_status = "available" if original_url else "unavailable"
        preview_error_code = None if original_url else "original_file_missing"
        markdown_source_mode = "rendered_original_raw_markdown"
    else:
        preview_error_code = "preview_unsupported"

    return OriginalFileViewerMetadata(
        original_file_name=version.original_file_name,
        download_file_name=f"{document_title}{extension or PurePath(version.original_file_name or '').suffix.lower()}",
        extension=extension or None,
        mime_type=mime_type,
        file_size=version.file_size,
        viewer_type=viewer_type,
        preview_status=preview_status,
        preview_error_code=preview_error_code,
        original_url=original_url,
        preview_url=None,
        download_url=original_url,
        markdown_source_mode=markdown_source_mode,
    )
