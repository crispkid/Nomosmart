from __future__ import annotations

from enum import StrEnum


class AuditAction(StrEnum):
    APP_ENCRYPTION_ROTATE = "security.app_encryption.rotate"
    REPORT_CSV_EXPORT = "report.csv.export"
    PROJECT_ARCHIVE_REQUESTED = "project.archive.requested"
    PROJECT_ARCHIVE_COMPLETED = "project.archive.cleanup.completed"
    PROJECT_ARCHIVE_FAILED = "project.archive.cleanup.failed"
    NOTIFICATION_PRODUCED = "notification.produced"
    DOCUMENT_UPLOAD = "document.upload"
    DOCUMENT_REEXTRACT = "document.reextract"
    DOCUMENT_SWITCH_ACTIVE = "document_version.switch_active"
    CHUNK_EDIT = "knowledge.chunk.edit"
    GRAPH_QUERY = "knowledge_graph.query"
    GRAPH_SYNC_RETRY = "graph_sync.retry"
    CHAT_QUERY = "project_chat.query"
    VALIDATION_RUN_CREATE = "validation_run.create"
    REVIEW_SUBMIT = "approval.submit"
    REVIEW_APPROVE = "approval.approve"
    REVIEW_REJECT = "approval.reject"
    INTEGRATION_CLIENT_CREATE = "integration_client.create"
    INTEGRATION_CLIENT_ROTATE = "integration_client.key.rotate"
    RUNTIME_SECRET_REFERENCE_DENIED = "runtime_secret.reference.denied"
    RUNTIME_SECRET_RESOLUTION_FAILED = "runtime_secret.resolution.failed"


class ProjectCapability(StrEnum):
    UPLOAD = "can_upload"
    UPDATE_SOURCE = "can_update_source"
    START_EXTRACTION = "can_start_extraction"
    REEXTRACT = "can_reextract"
    EDIT_CHUNKS = "can_edit_chunks"
    CREATE_REFERENCE = "can_create_reference"
    SYNC_SOURCE = "can_sync_source"
    VIEW_GRAPH = "can_view_graph"
    SUBMIT_REVIEW = "can_submit_review"
    MANAGE_LIFECYCLE = "can_manage_lifecycle"
    ARCHIVE_PROJECT = "can_archive_project"
    RETRY_ARCHIVE_CLEANUP = "can_retry_archive_cleanup"
    # CHG-514 D514-06: additive keys computed from the member's role template.
    CHAT_TEST = "can_chat_test"
    ADD_VALIDATION_QUESTIONS = "can_add_validation_questions"


PROJECT_CAPABILITY_KEYS = tuple(capability.value for capability in ProjectCapability)


def empty_project_capabilities() -> dict[str, bool]:
    return {capability: False for capability in PROJECT_CAPABILITY_KEYS}
