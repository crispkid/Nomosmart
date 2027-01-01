from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, computed_field, field_validator, model_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class UserRoleSummary(BaseModel):
    id: UUID
    name: str
    sources: list[str]


class UserSummary(ORMModel):
    id: UUID
    employee_id: str | None
    keycloak_user_id: str | None
    directory_source_id: UUID | None = None
    directory_object_id: str | None = None
    directory_enabled: bool = True
    locally_disabled: bool = False
    email: str | None
    given_name: str | None
    family_name: str | None
    display_name: str
    department: str | None
    title: str | None
    auth_source: str
    is_active: bool
    knowledge_owner: bool = False
    roles: list[UserRoleSummary] = Field(default_factory=list)
    system_notes: str | None = None
    last_synced_at: datetime | None
    # CHG-497 LOGIN497-002: only in System Management reads; the project-member picker leaves it out.
    last_login_at: datetime | None = None


class UserStatusUpdate(BaseModel):
    is_active: bool


REMOVED_MANAGER_DELEGATE_FIELDS = ("manager_delegate_user_id", "manager_delegate_start_at", "manager_delegate_end_at")


class UserLocalUpdate(BaseModel):
    knowledge_owner: bool | None = None
    system_notes: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="before")
    @classmethod
    def refuse_removed_delegate_fields(cls, value):
        # CHG-480 DELEG480-002: manager delegates were removed; sending them is an explicit error, never ignored.
        if isinstance(value, dict) and any(name in value for name in REMOVED_MANAGER_DELEGATE_FIELDS):
            raise ValueError("manager delegate fields were removed")
        return value


class RoleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None


class RoleUpdate(BaseModel):
    lock_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    is_active: bool | None = None


class RoleResponse(ORMModel):
    id: UUID
    name: str
    description: str | None
    is_active: bool
    is_system: bool
    lock_version: int = 1


class PermissionValue(BaseModel):
    module_name: str
    function_name: str
    can_view: bool = False
    can_create: bool = False
    can_edit: bool = False
    can_delete: bool = False
    can_execute: bool = False


class PermissionMatrixUpdate(BaseModel):
    lock_version: int = Field(ge=1)
    permissions: list[PermissionValue]


class PermissionMatrixResponse(BaseModel):
    lock_version: int
    permissions: list[PermissionValue]
    # CHG-513 SYSPERM513-004: true for system-admin, whose matrix always holds every permission.
    fixed: bool = False


class RoleUsersUpdate(BaseModel):
    lock_version: int = Field(ge=1)
    user_ids: list[UUID]


class RoleUserResponse(BaseModel):
    user_id: UUID
    source: str


class RoleUsersResponse(BaseModel):
    lock_version: int
    users: list[RoleUserResponse]


class ProjectMemberInput(BaseModel):
    user_id: UUID
    roles: list[str]


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    llm_model_id: UUID | None = None
    embedding_model_id: UUID | None = None
    ocr_model_id: UUID | None = None
    tagging_model_id: UUID | None = None  # CHG-510 TAGM510-002
    members: list[ProjectMemberInput] = Field(default_factory=list)


class EmbeddingRebuildConsent(BaseModel):
    """CHG-511 REEMB511-001/002: consent to rebuild vectors and to proceed on an estimate."""
    rebuild: bool = False
    estimate_acknowledged: bool = False
    shown_estimate: dict[Annotated[str, StringConstraints(max_length=40)], int] | None = Field(default=None, max_length=10)
    estimate_id: UUID | None = None  # CHG-610 RBEST610-002: the background estimate that was shown


class EmbeddingRebuildDocument(BaseModel):
    document_id: UUID
    title: str | None = None
    reason: str | None = None


class EmbeddingRebuildEstimate(BaseModel):
    document_count: int
    version_count: int
    chunk_count: int
    estimated_tokens: int
    estimate_method: str
    incompatible_documents: list[EmbeddingRebuildDocument] = Field(default_factory=list)
    incompatible_document_count: int = 0  # CHG-610: the list above holds at most 100
    reusable_version_count: int = 0  # CHG-610 RBKEEP610-001: versions whose kept vectors are reused (no tokens)


class EmbeddingRebuildEstimateJob(BaseModel):
    """CHG-610 RBEST610-001: the background estimate behind the numbers."""
    id: UUID
    status: str
    done_versions: int
    total_versions: int
    error_code: str | None = None
    expires_at: datetime | None = None


class EmbeddingRebuildPlan(BaseModel):
    """What an Embedding change of one project needs (REEMB511-001, 002, 009, 010; RBEST610-001)."""
    required: bool
    estimate: EmbeddingRebuildEstimate | None = None
    estimate_job: EmbeddingRebuildEstimateJob | None = None
    documents_in_review: list[EmbeddingRebuildDocument] = Field(default_factory=list)
    documents_processing: list[EmbeddingRebuildDocument] = Field(default_factory=list)
    other_rebuild_running: bool = False
    other_rebuild_project_name: str | None = None


class EmbeddingRebuildRunResponse(BaseModel):
    id: UUID
    project_id: UUID
    project_name: str | None = None
    status: str
    from_model_id: UUID
    to_model_id: UUID
    total_versions: int
    done_versions: int
    requested_by_name: str | None = None
    request_source: str
    queued_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_code: str | None = None
    estimate: dict[str, Any] = Field(default_factory=dict)
    phase: str | None = None  # CHG-610 RBPROG610-001: building | switching | backfilling
    filled_chunks: int = 0
    total_chunks: int = 0


class ProjectEmbeddingRebuildStatus(BaseModel):
    running: bool
    latest: EmbeddingRebuildRunResponse | None = None


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    llm_model_id: UUID | None = None
    embedding_model_id: UUID | None = None
    ocr_model_id: UUID | None = None
    tagging_model_id: UUID | None = None  # CHG-510 TAGM510-002
    # CHG-510 PMOD510-003/005 (D510-16): optional record that the user confirmed the listed change impacts.
    impact_acknowledged: bool | None = None
    acknowledged_impacts: list[Annotated[str, StringConstraints(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=20)
    embedding_rebuild_consent: EmbeddingRebuildConsent | None = None  # CHG-511 REEMB511-001
    lock_version: int = Field(ge=1)


class ProjectModelChangeImpactRequest(BaseModel):
    """CHG-510 PMOD510-003: the proposed model set (unchanged fields omitted) for one or more projects."""
    project_ids: list[UUID] = Field(min_length=1, max_length=200)
    llm_model_id: UUID | None = None
    embedding_model_id: UUID | None = None
    ocr_model_id: UUID | None = None
    tagging_model_id: UUID | None = None


class ProjectModelChangeExternalService(BaseModel):
    field: str
    provider: str
    endpoint_host: str | None = None


class ProjectModelChangeImpactItem(BaseModel):
    project_id: UUID
    project_name: str
    changed: list[Literal["chat", "embedding", "ocr", "tagging"]]
    impacts: list[str]
    external_services: list[ProjectModelChangeExternalService]
    chat_embedding_compatible: bool
    new_chat_model_has_prompt: bool
    processing_document_count: int
    validation_result_count: int
    embedding_rebuild: EmbeddingRebuildPlan | None = None  # CHG-511: only when the Embedding model changes


class ProjectModelChangeImpactResponse(BaseModel):
    items: list[ProjectModelChangeImpactItem]


class ProjectMemberUpdate(BaseModel):
    roles: list[str]
    lock_version: int = Field(ge=1)
    # CHG-514 D514-08: the role template for a non-Owner member (null: the built-in template of the role).
    role_template_id: UUID | None = None


class ProjectMemberResponse(BaseModel):
    user_id: UUID
    given_name: str | None = None
    family_name: str | None = None
    display_name: str
    email: str | None
    roles: list[str]
    role_template_id: UUID | None = None
    role_template_name: str | None = None
    role_template_builtin_key: str | None = None


class ProjectRoleTemplateResponse(BaseModel):
    """CHG-514 PROLE514-002: a project role template with how many members and projects use it."""
    id: UUID
    name: str
    description: str | None = None
    operations: list[str]
    builtin_key: str | None = None
    is_active: bool
    lock_version: int
    member_count: int = 0
    project_count: int = 0
    created_at: datetime
    updated_at: datetime


class ProjectRoleTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    operations: list[str] = Field(max_length=20)


class ProjectRoleTemplateUpdate(BaseModel):
    lock_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    operations: list[str] | None = Field(default=None, max_length=20)
    is_active: bool | None = None


class ProjectMemberCandidate(BaseModel):
    id: UUID
    employee_id: str | None = None
    email: str | None = None
    given_name: str | None = None
    family_name: str | None = None
    display_name: str
    is_active: bool


class ProjectMemberCandidatePage(BaseModel):
    items: list[ProjectMemberCandidate]
    total: int
    offset: int
    limit: int
    ineligible_match_count: int


class ProjectOwnerSummary(BaseModel):
    """CHG-495 UIRD-API-002: a Project Owner as the project list and header show it."""
    user_id: UUID
    display_name: str


class ProjectResponse(ORMModel):
    id: UUID
    name: str
    description: str | None
    status: str
    llm_model_id: UUID | None
    embedding_model_id: UUID | None
    ocr_model_id: UUID | None
    tagging_model_id: UUID | None = None  # CHG-510 TAGM510-002; NULL = system default Tagging model
    model_configuration_state: Literal["ready", "incomplete"]
    pdf_model_state: Literal["configured", "not_configured", "invalid"]
    lock_version: int
    archived_at: datetime | None = None
    archived_by: UUID | None = None
    archive_cleanup_status: str | None = None
    is_owner: bool = False
    current_user_project_roles: list[str] = Field(default_factory=list)
    document_count: int = 0
    published_version_count: int = 0
    last_activity_at: datetime | None = None
    capabilities: dict[str, bool] = Field(default_factory=dict)
    rerank_enabled: bool = False  # CHG-486 RERANK486-004
    # CHG-495 UIRD-API-002 (additive): filled by GET /projects and GET /projects/{id}; other endpoints keep the defaults.
    owners: list[ProjectOwnerSummary] = Field(default_factory=list)
    published_document_count: int = 0
    chunk_count: int = 0
    derived_status: Literal["processing", "published", "draft", "deactivated"] | None = None


class ProjectStatusCounts(BaseModel):
    """CHG-495 UIRD-API-002: visible projects per derived status, for the project list chips and header."""
    total: int
    processing: int
    published: int
    draft: int
    deactivated: int
    published_document_total: int


class ProjectRetrievalSettingsResponse(BaseModel):
    """CHG-486 RERANK486-004: the project rerank switch as the project settings page shows it."""
    rerank_enabled: bool
    rerank_available: bool
    can_edit: bool
    # TOPKP486-003: the system defaults the chat screen shows next to its advanced settings.
    retrieval_top_k: int = 5
    retrieval_top_p: float = 1.0


class ProjectRetrievalSettingsUpdate(BaseModel):
    rerank_enabled: bool


class ProjectArchiveImpactResponse(BaseModel):
    project_id: UUID
    project_name: str
    lock_version: int
    completed_document_count: int
    completed_version_count: int
    unfinished_version_count: int
    unfinished_document_count: int
    deleted_document_count: int
    unfinished_file_count: int
    unfinished_pipeline_count: int
    unfinished_sync_count: int
    unfinished_validation_count: int
    unfinished_approval_count: int
    unfinished_staging_index_count: int
    unfinished_embedding_build_count: int
    unfinished_graph_count: int


class ProjectArchiveRequest(BaseModel):
    lock_version: int = Field(ge=1)
    confirmation_name: str = Field(min_length=1, max_length=255)


class PipelineExecutionSummary(BaseModel):
    phase: str
    attempt: int
    progress_revision: int
    updated_at: datetime
    heartbeat_at: datetime | None = None
    completed_units: int
    total_units: int | None = None
    unit: Literal["pages", "steps"] | None = None
    safe_error_code: str | None = None
    poll_interval_seconds: int
    background_poll_interval_seconds: int


class PipelineSummary(BaseModel):
    id: UUID | None = None
    status: str
    progress_percent: float
    current_step_name: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    execution: PipelineExecutionSummary | None = None


class ChunkingIssue(BaseModel):
    code: Literal["chunk_atomic_unit_too_large", "chunk_model_capacity_unavailable", "chunk_source_unresolved"]
    unit_type: str = "document"
    node_id: str | None = None
    table_id: str | None = None
    row_start: int | None = None
    row_end: int | None = None
    start_offset: int = 0
    end_offset: int = 0
    offset_unit: Literal["unicode_code_point"] = "unicode_code_point"
    canonical_sha256: str | None = None
    input_tokens: int | None = None
    input_token_limit: int | None = None
    tokenizer_version: str | None = None
    capacity_source: str = "unavailable"
    can_edit_content: bool = False
    action_required: str = "check_source"


class PipelineStepSummary(BaseModel):
    id: UUID
    step_name: str
    status: str
    progress_percent: float
    progress_message: str | None = None
    retry_count: int
    output_artifact_ref: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_message: str | None = None
    input_mode: Literal["page_images", "native_pdf"] | None = None
    ocr_call_state: Literal["idle", "in_flight", "unconfirmed"] | None = None
    page_output_token_limit: int | None = None
    request_output_token_limit: int | None = None
    page_map_status: Literal["known", "unknown"] | None = None
    source_precision: Literal["page", "document"] | None = None
    document_output_token_limit: int | None = None
    confirmed_output_tokens: int | None = None
    remaining_output_tokens: int | None = None
    chunking_issue: ChunkingIssue | None = None
    retry_allowed: bool | None = None
    processed_pages: int | None = None
    total_pages: int | None = None
    error_code: str | None = None


class PipelineRunDetail(PipelineSummary):
    project_id: UUID
    document_id: UUID | None = None
    document_version_id: UUID | None = None
    run_type: str
    steps: list[PipelineStepSummary] = Field(default_factory=list)


class PipelineRunDetailList(BaseModel):
    """The requested runs that are visible in the project, in the order asked for (CHG-635)."""

    items: list[PipelineRunDetail]


class RetryPipelineStepPayload(BaseModel):
    step_name: str = Field(min_length=1, max_length=100)


class DocumentVersionSummary(BaseModel):
    id: UUID
    active_chunk_count: int | None = None
    created_by: UUID | None = None
    created_by_name: str | None = None
    version_label: str
    status: str
    original_file_name: str | None
    canonical_extension: str | None
    mime_type: str | None
    file_size: int | None
    ocr_model_id: UUID | None
    ocr_config_version: int | None
    lock_version: int = 1
    created_at: datetime
    updated_at: datetime


class DocumentServiceSourceSummary(BaseModel):
    data_source_id: UUID
    service_type: str
    location: str
    schedule_mode: str
    cron_expression: str | None = None
    timezone: str | None = None


class DocumentReferenceSourceSummary(BaseModel):
    reference_id: UUID | None = None
    source_project_id: UUID
    source_document_id: UUID
    source_version_id: UUID
    project_name: str
    document_name: str
    snapshot_version: str
    latest_active_version: str | None = None
    has_access: bool = False
    status: str
    detected_at: datetime | None = None
    pending_event_count: int = 0


class DocumentSupersededBy(BaseModel):
    document_id: UUID
    title: str


class DocumentSummary(BaseModel):
    id: UUID
    created_by_name: str | None = None
    project_id: UUID
    document_code: str
    title: str
    source_type: str
    status: str
    created_by: UUID | None
    lock_version: int
    created_at: datetime
    updated_at: datetime
    latest_version: DocumentVersionSummary | None = None
    versions: list[DocumentVersionSummary] = Field(default_factory=list)
    latest_pipeline: PipelineSummary | None = None
    service_source: DocumentServiceSourceSummary | None = None
    reference_source: DocumentReferenceSourceSummary | None = None
    capabilities: dict[str, bool] = Field(default_factory=dict)
    # CHG-446 SUPER446-006: published documents that supersede this one.
    superseded_by: list[DocumentSupersededBy] = Field(default_factory=list)


class DocumentSummaryPage(BaseModel):
    """One page of the project document list (OPT424-016); next_cursor is null on the last page."""

    items: list[DocumentSummary]
    next_cursor: str | None = None


class DocumentCounts(BaseModel):
    """How many documents the project has and how many the list shows in each state (CHG-629 DOCSUM629-001)."""

    total: int
    active: int
    inactive: int
    processing: int
    failed: int
    ready_for_extraction: int


class DocumentUploadResult(BaseModel):
    index: int
    filename: str
    status: Literal["success", "failed"]
    document: DocumentSummary | None = None
    started_extraction: bool = False
    error_code: str | None = None
    message: str | None = None
    error_details: dict[str, Any] | None = None


class DocumentDuplicateCheckPayload(BaseModel):
    """CHG-497 DUP497-001: content hashes the browser computed for the files it is about to upload."""
    sha256: list[str] = Field(min_length=1, max_length=50)

    @field_validator("sha256")
    @classmethod
    def _hex_digests(cls, values: list[str]) -> list[str]:
        if any(len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value) for value in values):
            raise ValueError("sha256 values must be 64 lowercase hexadecimal characters")
        return values


class DocumentDuplicateMatch(BaseModel):
    sha256: str
    document_id: UUID
    title: str
    version_id: UUID
    version_label: str | None


class DocumentDuplicateCheckResponse(BaseModel):
    matches: list[DocumentDuplicateMatch]


class DocumentUploadResponse(BaseModel):
    request_id: str
    success_count: int
    failed_count: int
    results: list[DocumentUploadResult]


class DocumentUpdateResponse(BaseModel):
    document: DocumentSummary
    latest_pipeline: PipelineSummary | None = None
    no_change: bool = False
    message: str | None = None


class DocumentReextractPayload(BaseModel):
    source_version_id: UUID
    source_content_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[a-fA-F0-9]{64}$")
    lock_version: int = Field(ge=1)
    ocr_model_id: UUID | None = None
    force_ocr: bool = False


class DocumentReextractResponse(BaseModel):
    document_id: UUID
    source_version_id: UUID
    document_version_id: UUID
    version_label: str
    pipeline_run_id: UUID
    status: str


class DataSourceConnectionOptions(BaseModel):
    credential_modes: list[Literal["secret_reference", "inline"]]
    default_timezone: str


class DataSourceConnectionPayload(BaseModel):
    service_type: Literal["S3", "HTTP_API"]
    name: str = Field(min_length=1, max_length=255)
    host: str = Field(default="", max_length=500)
    port: int = Field(ge=1, le=65535)
    username: str = Field(default="", max_length=255)
    credential: str | None = Field(default=None, max_length=8000)
    credential_secret_ref: str | None = Field(default=None, max_length=1000)
    bucket: str | None = Field(default=None, max_length=255)
    region: str | None = Field(default=None, max_length=100)
    remote_path: str = Field(default="", max_length=2000)
    file_name: str = Field(min_length=1, max_length=255)
    schedule_mode: Literal["once", "cron"] = "once"
    cron_expression: str | None = Field(default=None, max_length=255)
    timezone: str = Field(default="Asia/Taipei", min_length=1, max_length=100)
    verify_tls: bool = True
    url: str | None = Field(default=None, max_length=2000)
    headers: dict[str, str] = Field(default_factory=dict)
    auth_mode: Literal["none", "bearer", "api_key_header"] = "none"
    api_key_header_name: str | None = Field(default=None, max_length=100)
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    max_bytes: int | None = Field(default=None, ge=1)


class DataSourceConnectionTestPayload(DataSourceConnectionPayload):
    file_name: str = Field(default="", max_length=255)

    @model_validator(mode="after")
    def require_remote_file_name(self):
        if self.service_type != "HTTP_API" and not self.file_name:
            raise ValueError("Remote file connection tests require a file name")
        return self


class DataSourceConnectionTestResponse(BaseModel):
    status: Literal["success", "configuration_valid", "unavailable", "failed"]
    detail_code: str
    message: str
    credential_configured: bool
    fingerprint: str | None = None
    latency_ms: int | None = None
    tested_at: datetime | None = None


class DataSourceResponse(ORMModel):
    id: UUID
    project_id: UUID
    service_type: str
    name: str
    connection_metadata: dict[str, Any]
    source_identity: dict[str, Any]
    schedule_mode: str
    cron_expression: str | None
    timezone: str
    enabled: bool
    last_sync_status: str | None
    last_synced_at: datetime | None
    next_run_at: datetime | None
    lock_version: int
    created_by: UUID | None
    created_at: datetime
    updated_at: datetime
    credential_configured: bool = False
    last_test_status: str | None = None
    last_tested_at: datetime | None = None
    last_test_fingerprint: str | None = None
    last_test_latency_ms: int | None = None
    last_test_detail_code: str | None = None
    last_test_actor_id: UUID | None = None


class DataSyncRunResponse(ORMModel):
    id: UUID
    data_connection_id: UUID
    document_id: UUID
    trigger_type: str
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    content_fingerprint: str | None
    remote_metadata: dict[str, Any]
    document_version_id: UUID | None
    error_code: str | None
    error_summary: str | None
    retry_count: int
    created_at: datetime


class DataSourceCreateResponse(BaseModel):
    data_source: DataSourceResponse
    document: DocumentSummary
    sync_run: DataSyncRunResponse


class StartExtractionPayload(BaseModel):
    ocr_model_id: UUID | None = None
    force_ocr: bool = False


class StartExtractionResponse(BaseModel):
    document: DocumentSummary
    pipeline: PipelineSummary


class SubmitReviewPayload(BaseModel):
    evidence_revision: str = Field(min_length=64, max_length=64)
    lock_version: int = Field(ge=1)
    owner_user_id: UUID | None = None


class ApprovalDecisionPayload(BaseModel):
    lock_version: int = Field(ge=1)
    comment: str | None = Field(default=None, max_length=4000)


class ApprovalRejectPayload(ApprovalDecisionPayload):
    comment: str = Field(min_length=1, max_length=4000)


class ReviewRoutePerson(BaseModel):
    id: UUID
    display_name: str


class ApprovalAdministrationTask(BaseModel):
    """CHG-467 REVROUTE467-009: one in-progress review task for approval administration."""
    id: UUID
    approval_request_id: UUID
    project_id: UUID
    project_name: str
    document_id: UUID
    document_title: str
    version_label: str | None = None
    review_stage: str
    review_route: str
    assignee: ReviewRoutePerson | None = None
    submitter: ReviewRoutePerson | None = None
    submitted_at: datetime
    lock_version: int
    unattended: bool


class ApprovalAdministrationTaskPage(BaseModel):
    items: list[ApprovalAdministrationTask]
    total: int


class ApprovalReassignPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignee_user_id: UUID
    reason: str = Field(min_length=1, max_length=500)
    lock_version: int = Field(ge=1)


class ApprovalAdministrativeReturnPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)
    lock_version: int = Field(ge=1)


class PublishVersionPayload(BaseModel):
    lock_version: int = Field(ge=1)
    impact_confirmed: bool = True


class SwitchActiveVersionPayload(BaseModel):
    lock_version: int = Field(ge=1)
    impact_confirmed: bool
    audit_reason: str = Field(min_length=1, max_length=1000)


class LifecycleUpdatePayload(BaseModel):
    lock_version: int = Field(ge=1)
    status: str
    impact_confirmed: bool = False
    reason: str | None = Field(default=None, max_length=1000)


class DocumentRenamePayload(BaseModel):
    """CHG-442 REN442-001: edit the document-level name (extension stays fixed)."""
    lock_version: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=400)


class LifecycleImpactResponse(BaseModel):
    document_id: UUID
    requested_status: str
    impacted_reference_count: int
    impacted_active_version_count: int
    requires_confirmation: bool
    # CHG-452 REVDEL452-002: approval requests still waiting for a reviewer; deletion is refused while > 0.
    pending_review_count: int = 0


class DocumentReferenceCreatePayload(BaseModel):
    source_document_id: UUID
    source_version_id: UUID | None = None
    reference_mode: Literal["linked", "detached"] = "linked"


class ReferenceSourceVersionResponse(BaseModel):
    id: UUID
    version_label: str
    status: str
    is_active: bool
    created_at: datetime


class ReferenceExistingTargetResponse(BaseModel):
    target_document_id: UUID
    target_title: str
    source_version_label: str


class ReferenceSourceDocumentResponse(BaseModel):
    id: UUID
    title: str
    owner: str | None = None
    versions: list[ReferenceSourceVersionResponse] = Field(default_factory=list)
    duplicate: ReferenceExistingTargetResponse | None = None


class ReferenceSourceProjectResponse(BaseModel):
    id: UUID
    name: str
    status: str
    documents: list[ReferenceSourceDocumentResponse] = Field(default_factory=list)


class DocumentReferenceImportItemPayload(BaseModel):
    source_document_id: UUID
    source_version_id: UUID
    old_version_confirmed: bool = False
    # CHG-442 REN442-004 (G2-A): a copy is an independent document and needs its own site-wide unique name.
    title: str | None = Field(default=None, max_length=200)


class DocumentReferenceImportPayload(BaseModel):
    mode: Literal["reference", "copy"] = "reference"
    items: list[DocumentReferenceImportItemPayload] = Field(min_length=1, max_length=20)


class DocumentReferenceImportResult(BaseModel):
    status: Literal["created", "skipped", "failed"]
    document: DocumentSummary | None = None
    reference: DocumentReferenceResponse | None = None
    error_code: str | None = None
    message: str | None = None
    error_details: dict[str, Any] | None = None


class DocumentReferenceImportResponse(BaseModel):
    results: list[DocumentReferenceImportResult]


class DocumentReferenceUpdatePayload(BaseModel):
    source_version_id: UUID
    old_version_confirmed: bool = False


class DocumentReferenceResponse(ORMModel):
    id: UUID
    target_project_id: UUID
    target_document_id: UUID
    source_project_id: UUID
    source_document_id: UUID
    source_version_id: UUID
    source_project_name_snapshot: str
    source_document_name_snapshot: str
    reference_mode: str
    status: str
    created_by: UUID | None
    last_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DocumentReferenceEventResponse(ORMModel):
    id: UUID
    reference_id: UUID
    event_type: str
    source_project_id: UUID
    source_document_id: UUID
    old_source_version_id: UUID | None
    new_source_version_id: UUID | None
    message: str
    is_read: bool
    resolved_at: datetime | None
    created_at: datetime


class ImpactedReferenceProject(BaseModel):
    target_project_id: UUID
    reference_count: int


class ImpactedReferenceProjectsResponse(BaseModel):
    source_document_id: UUID
    projects: list[ImpactedReferenceProject]


class ReviewRecordResponse(ORMModel):
    id: UUID
    review_stage: str
    reviewer_id: UUID
    reviewer_name: str | None = None
    delegated_from_user_id: UUID | None
    status: str
    comment: str | None
    created_at: datetime


class ApprovalChunkEvidence(BaseModel):
    id: UUID
    chunk_index: int
    title: str | None
    content: str
    markdown_content: str | None
    display_markdown: str | None = None
    retrieval_text: str | None = None
    embedding_content_hash: str | None = None
    content_type: str
    heading_path: list[str] = Field(default_factory=list)
    heading_level: int | None = None
    page_start: int | None = None
    page_end: int | None = None
    sequence: int | None = None
    stable_chunk_key: str | None = None
    source_mapping: list
    token_count: int | None
    confidence_score: float | None
    lineage_id: UUID
    parent_chunk_id: UUID | None = None
    revision: int = 0
    change_type: str = "generated"
    tags: list[str] = Field(default_factory=list)
    tag_details: list["KnowledgeTagResponse"] = Field(default_factory=list)


class ProcessingDebugNode(BaseModel):
    id: str
    type: str
    text: str
    markdown: str
    start_offset: int
    end_offset: int
    sequence: int
    heading_path: list[str] = Field(default_factory=list)
    heading_level: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProcessingDebugChunk(BaseModel):
    id: UUID
    chunk_index: int
    sequence: int | None = None
    stable_chunk_key: str | None = None
    raw_markdown: str | None = None
    display_markdown: str | None = None
    display_text: str
    retrieval_text: str | None = None
    heading_path: list[str] = Field(default_factory=list)
    token_count: int | None = None
    embedding_content_hash: str | None = None
    source_mapping: list[Any] = Field(default_factory=list)
    processing_metadata: dict[str, Any] = Field(default_factory=dict)


class ProcessingDebugResponse(BaseModel):
    document_id: UUID
    document_version_id: UUID
    markdown_artifact_status: str
    raw_markdown: str | None = None
    parser_version: str | None = None
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    nodes: list[ProcessingDebugNode] = Field(default_factory=list)
    chunks: list[ProcessingDebugChunk] = Field(default_factory=list)
    processing_versions: dict[str, Any] = Field(default_factory=dict)


class KnowledgeTagResponse(BaseModel):
    tag_id: UUID
    tag_text: str
    source: str
    confidence_score: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_by: UUID | None = None
    created_at: datetime


class ManualChunkCreatePayload(BaseModel):
    content: str = Field(min_length=1, max_length=50000)
    view_mode: Literal["original", "markdown"]
    source_anchor: str = Field(min_length=1, max_length=500)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    offset_unit: Literal["unicode_code_point"] | None = None
    offset_scope: Literal["canonical_markdown", "source_anchor"] | None = None
    lock_version: int = Field(ge=1)


class ContentUpdatePayload(BaseModel):
    model_config = {"extra": "forbid"}
    document_lock_version: int = Field(ge=1, strict=True)
    lock_version: int = Field(ge=1, strict=True)
    base_content_revision: int = Field(ge=1, strict=True)
    base_canonical_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    markdown: str
    reason: str | None = Field(default=None, max_length=500)
    recover_update_id: UUID | None = None


class ContentCancelPayload(BaseModel):
    model_config = {"extra": "forbid"}
    document_lock_version: int = Field(ge=1, strict=True)
    lock_version: int = Field(ge=1, strict=True)
    base_content_revision: int = Field(ge=1, strict=True)
    base_canonical_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ContentRetryPayload(BaseModel):
    model_config = {"extra": "forbid"}
    lock_version: int = Field(ge=1, strict=True)


class ChunkEditPayload(BaseModel):
    content: str = Field(min_length=1, max_length=50000)
    markdown_content: str | None = Field(default=None, max_length=50000)
    title: str | None = Field(default=None, max_length=500)
    source_mapping: list[dict[str, Any]] = Field(min_length=1, max_length=100)
    lock_version: int = Field(ge=1)


class KnowledgeTagCreatePayload(BaseModel):
    tag_text: str = Field(min_length=1, max_length=80)


class KnowledgeAutoTagPayload(BaseModel):
    max_tags: int = Field(default=5, ge=1, le=12)


class ApprovalChatEvidence(BaseModel):
    id: UUID
    conversation_id: UUID
    conversation_title: str | None = None
    scope_mode: str | None = None
    document_version_id: UUID | None = None
    selected_document_version_ids: list[UUID] = Field(default_factory=list)
    question: str
    answer: str | None
    reference_docs: list[dict[str, Any]]
    evaluation: str
    revision_suggestion: str | None = None
    created_by: UUID
    asked_at: datetime
    answered_at: datetime | None


class ApprovalTaskResponse(ORMModel):
    id: UUID
    approval_request_id: UUID
    project_id: UUID
    project_name: str | None = None
    document_id: UUID
    document_title: str | None = None
    document_version_id: UUID
    version_label: str | None = None
    submitter_id: UUID
    submitter_given_name: str | None = None
    submitter_family_name: str | None = None
    submitter_name: str | None = None
    submitter_email: str | None = None
    priority: str = "normal"
    source_type: str | None = None
    assignee_user_id: UUID | None
    original_manager_user_id: UUID | None = None
    review_stage: str
    # CHG-467 REVROUTE467-006
    review_route: str = "manager"
    review_route_reason: str | None = None
    status: str
    lock_version: int
    submitted_at: datetime
    # CHG-497 DUE497-001: pending list only; submitted_at + PENDING_OVERDUE_HOURS.
    due_at: datetime | None = None
    completed_at: datetime | None
    created_at: datetime


class ApprovalRequestResponse(ORMModel):
    id: UUID
    project_id: UUID
    project_name: str | None = None
    document_id: UUID
    document_title: str | None = None
    document_version_id: UUID
    version_label: str | None = None
    submitter_id: UUID
    submitter_given_name: str | None = None
    submitter_family_name: str | None = None
    submitter_name: str | None = None
    submitter_email: str | None = None
    owner_user_id: UUID | None
    evidence_revision: str | None = None
    priority: str = "normal"
    source_type: str | None = None
    status: str
    # CHG-467 REVROUTE467-006
    review_route: str = "manager"
    review_route_reason: str | None = None
    current_task_id: UUID | None
    submitted_at: datetime
    approved_at: datetime | None
    published_at: datetime | None
    cancelled_at: datetime | None
    created_at: datetime


class ApprovalFilterOption(BaseModel):
    id: UUID
    label: str


class ApprovalFilterOptionPage(BaseModel):
    items: list[ApprovalFilterOption]
    next_cursor: str | None = None
    has_more: bool


class ApprovalTaskPage(BaseModel):
    items: list[ApprovalTaskResponse]
    next_cursor: str | None = None
    has_more: bool


class ApprovalRequestPage(BaseModel):
    items: list[ApprovalRequestResponse]
    next_cursor: str | None = None
    has_more: bool


class ApprovalPendingPublishResponse(BaseModel):
    approval_request_id: UUID | None = None
    approval_task_id: UUID | None = None
    project_id: UUID
    project_name: str | None = None
    document_id: UUID
    document_title: str | None = None
    document_version_id: UUID
    version_label: str | None = None
    version_status: str
    lock_version: int
    submitter_id: UUID | None = None
    submitter_given_name: str | None = None
    submitter_family_name: str | None = None
    submitter_name: str | None = None
    submitter_email: str | None = None
    approved_at: datetime | None = None


class ApprovalPendingPublishPage(BaseModel):
    items: list[ApprovalPendingPublishResponse]
    total: int = Field(ge=0)
    has_more: bool
    next_cursor: str | None = None


class ApprovalTaskDetail(BaseModel):
    task: ApprovalTaskResponse
    request: ApprovalRequestResponse
    document: DocumentSummary
    version: DocumentVersionSummary
    latest_version_id: UUID
    evidence_stale: bool = False
    read_only: bool = False
    read_only_reason: str | None = None
    allowed_decisions: list[str] = Field(default_factory=list)  # F454-RETURN-01 RET454-003
    evidence_revision: str | None = None
    evidence_generated_at: datetime | None = None
    evidence_verifiable: bool = False
    evidence_manifest: dict[str, Any] | None = None
    original_file: "OriginalFileViewerMetadata | None" = None
    document_layout: "DocumentLayoutArtifact | None" = None
    source_text: str | None = None
    markdown_text: str | None = None
    markdown_artifact_status: Literal["available", "processing", "missing", "failed", "invalid"] = "missing"
    markdown_artifact_reason_code: str | None = None
    source_mapping_available: bool = False
    markdown_available_count: int = 0
    missing_markdown_count: int = 0
    document_tags: list[KnowledgeTagResponse] = Field(default_factory=list)
    review_records: list[ReviewRecordResponse] = Field(default_factory=list)
    chunks: list[ApprovalChunkEvidence] = Field(default_factory=list)
    chat_records: list[ApprovalChatEvidence] = Field(default_factory=list)


class DocumentChatAccess(BaseModel):
    mode: Literal["staging", "published", "history_only", "unavailable"]
    document_version_id: UUID
    query_enabled: bool = False
    reason_code: str | None = None


class ExtractionStationState(BaseModel):
    """CHG-442 STAGE442-002: pending -> ready (steps done, waiting for a person) -> confirmed."""
    station: int
    status: Literal["pending", "ready", "confirmed"]
    confirmed_at: datetime | None = None
    confirmed_by: UUID | None = None


class StationConfirmPayload(BaseModel):
    lock_version: int = Field(ge=1)


class KnowledgeDetailResponse(BaseModel):
    staging_retention: dict[str, Any] | None = None
    # CHG-442: station state, the station a person is working on now, and chunk overlaps (CHUNK442-003).
    stations: list[ExtractionStationState] = Field(default_factory=list)
    current_station: int | None = None
    station_reuse: dict[str, int] | None = None
    overlapping_chunks: dict[str, list[str]] = Field(default_factory=dict)
    overlap_group_count: int = 0
    document: DocumentSummary
    version: DocumentVersionSummary
    pipeline: PipelineRunDetail | None = None
    original_file: "OriginalFileViewerMetadata | None" = None
    document_layout: "DocumentLayoutArtifact | None" = None
    source_text: str | None = None
    markdown_text: str | None = None
    markdown_artifact_status: Literal["available", "processing", "missing", "failed", "invalid"] = "missing"
    markdown_artifact_reason_code: str | None = None
    source_mapping_available: bool = False
    markdown_available_count: int = 0
    missing_markdown_count: int = 0
    manual_edit_enabled: bool = False
    content_edit_mode: str = "readonly"
    content_edit_reason: str | None = None
    content_update: dict[str, Any] | None = None
    manual_edit_reason: str | None = None
    tag_edit_reason: str | None = None
    active_chunk_count: int = 0
    chunk_artifact_status: Literal["ready", "queued", "running", "failed", "chunks_required"] = "chunks_required"
    chunk_artifact_error_code: str | None = None
    chunk_artifact_retry_allowed: bool | None = None
    next_stage_allowed: bool = False
    next_stage_block_reason: str | None = None
    chat_access: DocumentChatAccess | None = None
    document_tags: list[KnowledgeTagResponse] = Field(default_factory=list)
    chunks: list[ApprovalChunkEvidence] = Field(default_factory=list)


class SubmissionEvidenceActor(BaseModel):
    user_id: UUID
    given_name: str | None = None
    family_name: str | None = None
    display_name: str
    email: str | None = None
    department: str | None = None
    title: str | None = None


class ReviewRouteResponse(BaseModel):
    """CHG-467 REVROUTE467-003: who will review this submission if it is sent now."""
    mode: str  # manager | delegate | project_owner_fallback | unavailable
    reviewer: ReviewRoutePerson | None = None
    original_manager: ReviewRoutePerson | None = None
    reason: str | None = None


class SubmissionEvidenceResponse(BaseModel):
    detail: KnowledgeDetailResponse
    evidence_revision: str
    lock_version: int
    generated_at: datetime
    next_stage_allowed: bool
    block_reasons: list[str] = Field(default_factory=list)
    can_submit_review: bool
    creator: SubmissionEvidenceActor | None = None
    manager: SubmissionEvidenceActor | None = None
    owners: list[SubmissionEvidenceActor] = Field(default_factory=list)
    models: dict[str, dict[str, Any]] = Field(default_factory=dict)
    content_type_counts: dict[str, int] = Field(default_factory=dict)
    chunk_count: int = 0
    tag_count: int = 0
    average_confidence: float | None = None
    graph: dict[str, Any] = Field(default_factory=dict)
    chat_records: list[ApprovalChatEvidence] = Field(default_factory=list)
    validation_runs: list[dict[str, Any]] = Field(default_factory=list)
    # CHG-442 REF442-004: unresolved references never block submission; reviewers see the counts.
    reference_summary: dict[str, int] = Field(default_factory=dict)
    overlap_group_count: int = 0
    review_route: ReviewRouteResponse | None = None


class OriginalFileViewerMetadata(BaseModel):
    original_file_name: str | None = None
    # CHG-442 REN442-002: current document name plus original extension; use this to save the file.
    download_file_name: str | None = None
    extension: str | None = None
    mime_type: str | None = None
    file_size: int | None = None
    viewer_type: Literal["download_only", "markdown", "unsupported"]
    preview_status: Literal["available", "pending", "unavailable", "failed"]
    preview_error_code: str | None = None
    original_url: str | None = None
    preview_url: str | None = None
    download_url: str | None = None
    markdown_source_mode: Literal["rendered_original_raw_markdown", "pipeline_markdown"] = "pipeline_markdown"


class DocumentLayoutBox(BaseModel):
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None


class DocumentLayoutListItem(BaseModel):
    text: str
    inline_markdown: str | None = None
    value: int | None = None
    children: list["DocumentLayoutListItem"] = Field(default_factory=list)
    child_lists: list["DocumentLayoutNestedList"] = Field(default_factory=list)
    continuation: bool = False


class DocumentLayoutNestedList(BaseModel):
    ordered: bool = False
    start: int = 1
    items: list[DocumentLayoutListItem] = Field(default_factory=list)


class DocumentLayoutSourceFragment(BaseModel):
    fragment_id: str
    kind: Literal["text", "table_header", "table_cell", "list_item", "code", "image"]
    ordinal_path: list[int] = Field(default_factory=list)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(ge=0)
    offset_unit: Literal["unicode_code_point"] = "unicode_code_point"
    repeated_context: bool = False
    text_start_offset: int | None = Field(default=None, ge=0)
    text_end_offset: int | None = Field(default=None, ge=0)


class DocumentLayoutBlock(BaseModel):
    id: str
    type: Literal["heading", "paragraph", "list", "table", "image", "caption", "code", "blockquote", "horizontal_rule", "unknown"] = "paragraph"
    source_anchor: str | None = None
    text: str | None = None
    inline_markdown: str | None = None
    level: int | None = None
    items: list[str] = Field(default_factory=list)
    list_ordered: bool | None = None
    list_start: int | None = None
    list_items: list[DocumentLayoutListItem] = Field(default_factory=list)
    table_header: list[str] = Field(default_factory=list)
    table_header_markdown: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    rows_markdown: list[list[str]] = Field(default_factory=list)
    caption: str | None = None
    caption_markdown: str | None = None
    image_source: str | None = None
    code_language: str | None = None
    confidence: float | None = None
    bbox: DocumentLayoutBox | None = None
    continuation_of: str | None = None
    continuation_index: int | None = None
    continuation_count: int | None = None
    source_start_offset: int | None = None
    source_end_offset: int | None = None
    continuation_text_start: int | None = None
    continuation_text_end: int | None = None
    source_fragments: list[DocumentLayoutSourceFragment] = Field(default_factory=list)


class DocumentLayoutPage(BaseModel):
    page_number: int
    width: float | None = None
    height: float | None = None
    blocks: list[DocumentLayoutBlock] = Field(default_factory=list)


class DocumentLayoutArtifact(BaseModel):
    status: Literal["available", "partial", "missing", "failed"]
    reason_code: str | None = None
    source: str | None = None
    layout_version: str | None = None
    pagination: dict[str, Any] = Field(default_factory=dict)
    warnings: list[dict[str, Any]] = Field(default_factory=list)
    pages: list[DocumentLayoutPage] = Field(default_factory=list)


class ApprovalSummary(BaseModel):
    pending_total: int
    pending_manager_review: int
    pending_owner_review: int
    my_submissions: int
    # CHG-495 UIRD-API-001/003 (additive): my queue older than the overdue threshold; my decisions of the last 7 days.
    pending_overdue: int = 0
    pending_overdue_hours: int = 48
    completed_last_7_days: int = 0
    average_wait_seconds: float | None = None


class ApprovalTextChange(BaseModel):
    op: Literal["added", "removed"]
    text: str


class ApprovalNameChanges(BaseModel):
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)


class ApprovalVersionChanges(BaseModel):
    """CHG-495 UIRD-API-004: what the submitted version changes against the document's previous published version."""
    approval_task_id: UUID
    document_version_id: UUID
    first_submission: bool
    previous_version_id: UUID | None = None
    previous_version_label: str | None = None
    text_status: Literal["available", "unavailable", "unchanged"] = "unavailable"
    lines_added: int = 0
    lines_removed: int = 0
    text_changes: list[ApprovalTextChange] = Field(default_factory=list)
    text_changes_truncated: bool = False
    tags: ApprovalNameChanges = Field(default_factory=ApprovalNameChanges)
    references: ApprovalNameChanges = Field(default_factory=ApprovalNameChanges)


class PublishResult(BaseModel):
    document_version_id: UUID
    status: str
    active_manifest_id: UUID
    publication_generation: int
    opensearch_index: str
    graph_sync_job_id: UUID


class ProjectGraphNode(BaseModel):
    id: str
    type: str
    label: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProjectGraphEdge(BaseModel):
    id: str
    source: str
    target: str
    type: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProjectGraphResponse(BaseModel):
    project_id: UUID | None = None
    nodes: list[ProjectGraphNode]
    edges: list[ProjectGraphEdge]
    truncated: bool = False
    node_limit: int = 120
    # CHG-495 UIRD-API-005 (additive, project graph only): the whole published graph before node_limit applies.
    total_node_count: int | None = None
    total_edge_count: int | None = None
    node_type_counts: dict[str, int] = Field(default_factory=dict)
    updated_at: datetime | None = None


class ProjectServingDocumentStatus(BaseModel):
    document_id: UUID
    document_title: str
    document_version_id: UUID
    version_label: str
    publication_generation: int
    chunk_count: int = 0
    index_ready: bool
    graph_sync_status: str | None = None
    graph_node_count: int | None = None
    graph_edge_count: int | None = None


class ProjectServingStatusResponse(BaseModel):
    project_id: UUID
    readiness: Literal["ready", "empty", "partial"]
    active_document_count: int
    ready_index_count: int
    graph_ready_count: int
    documents: list[ProjectServingDocumentStatus] = Field(default_factory=list)
    # Present in paged mode (OPT424-015, D424-15), null on the last page; since CHG-621 SRVCAP621-001 also on an
    # unpaged list that stopped at 1000 rows.
    next_cursor: str | None = None


class ChatDocumentItem(BaseModel):
    """The live document a document-level chat asks (CHG-624 LVLDOC624-001)."""

    document_id: UUID
    document_version_id: UUID
    title: str
    version_label: str | None = None
    source_type: str | None = None
    chunk_count: int = 0
    index_ready: bool


class ChatDocumentPage(BaseModel):
    items: list[ChatDocumentItem] = Field(default_factory=list)


class ProjectChatQueryPayload(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    document_version_ids: list[UUID] | None = None
    scope_mode: Literal["published", "document_staging"]
    # CHG-486 TOPKP486-003: None = system settings retrieval_top_k / retrieval_top_p.
    top_k: int | None = Field(default=None, ge=1, le=20)
    top_p: float | None = Field(default=None, ge=0.1, le=1.0)
    conversation_id: UUID | None = None
    conversation_title: str | None = Field(default=None, max_length=500)
    # CHG-435 MTURN435-001/009: multi-turn continuation (internal Open Responses entry only).
    previous_id: UUID | None = None
    conversation_mode: Literal["single", "multi"] | None = None
    truncation: Literal["auto", "disabled"] | None = None


class ProjectChatCitation(BaseModel):
    document_id: UUID
    document_version_id: UUID
    chunk_id: UUID
    chunk_index: int | None = None
    title: str | None = None
    score: float | None = None
    excerpt: str | None = None
    content_type: str | None = None
    heading_path: list[str] = Field(default_factory=list)
    page: int | None = None
    source_mapping: list[Any] = Field(default_factory=list)
    index_name: str | None = None
    # CHG-534 CITE534-001: the document's current name, read for each response and never persisted.
    document_title: str | None = None
    display_markdown: str | None = None
    generation_text: str | None = Field(default=None, exclude=True)
    raw_markdown: str | None = Field(default=None, exclude=True)
    # CHG-442 REF442-006/007: added because a retrieved document references it (or is referenced by it).
    via_reference: bool = False
    # CHG-450 SUBQ450-002: added by the search for a sub-question of a multi-part question.
    via_subquestion: bool = False


class ProjectChatQueryResponse(BaseModel):
    chat_record_id: UUID | None = None
    conversation_id: UUID | None = None
    conversation_title: str | None = None
    answer: str
    citations: list[ProjectChatCitation]
    manifest_version_ids: list[UUID]
    selected_version_ids: list[UUID] = Field(default_factory=list)
    # CHG-621 SCOPEALL621-002: "all" = the whole project (no versions listed), "selected" = the listed versions.
    document_scope: Literal["all", "selected"] = "selected"
    status: Literal["answered", "no_answer"] = "answered"
    retrieval_strategy: Literal["keyword", "vector", "hybrid"] = "keyword"
    prompt_version: str | None = None
    system_prompt_source: str | None = None
    system_prompt_version_id: UUID | None = None
    system_prompt_content_hash: str | None = None
    system_prompt_layers: list[dict[str, Any]] | None = None
    llm_model_id: UUID | None = None
    token_usage: dict[str, Any] | None = None
    latency_ms: int | None = None
    previous_response_id: UUID | None = None
    conversation_mode: Literal["single", "multi"] = "single"
    context: dict[str, Any] = Field(default_factory=dict)


class ProjectChatRecordResponse(BaseModel):
    id: UUID
    conversation_id: UUID
    conversation_title: str | None = None
    scope_mode: Literal["published", "document_staging"] | None = None
    selected_document_version_ids: list[UUID] = Field(default_factory=list)
    # CHG-621 SCOPEALL621-002: "all" = the whole project (no versions listed), "selected" = the listed versions.
    document_scope: Literal["all", "selected"] = "selected"
    question: str
    answer: str | None = None
    citations: list[ProjectChatCitation] = Field(default_factory=list)
    evaluation: Literal["correct", "needs_revision", "not_evaluated"] = "not_evaluated"
    revision_suggestion: str | None = None
    llm_model_id: UUID | None = None
    prompt_version: str | None = None
    system_prompt_source: str | None = None
    system_prompt_version_id: UUID | None = None
    system_prompt_content_hash: str | None = None
    system_prompt_layers: list[dict[str, Any]] | None = None
    token_usage: dict[str, Any] | None = None
    latency_ms: int | None = None
    asked_at: datetime
    answered_at: datetime | None = None
    # CHG-435 MTURN435-011: multi-turn context of this answer.
    previous_response_id: UUID | None = None
    history_turns: int = 0
    history_truncated: bool = False
    rewritten_query: str | None = None
    rewrite_status: Literal["not_needed", "rewritten", "failed"] = "not_needed"


class ProjectChatConversationResponse(BaseModel):
    id: UUID
    title: str
    scope_mode: Literal["published", "document_staging"] | None = None
    selected_document_version_ids: list[UUID]
    # CHG-621 SCOPEALL621-002: "all" = the whole project (no versions listed), "selected" = the listed versions.
    document_scope: Literal["all", "selected"] = "selected"
    message_count: int
    updated_at: datetime
    can_continue: bool = False
    created_by_user_id: UUID | None = None
    created_by_display_name: str | None = None
    is_mine: bool = False
    can_delete: bool = False
    can_evaluate: bool = False
    can_export: bool = False
    read_only_reason: str | None = None
    conversation_mode: Literal["single", "multi"] = "single"
    latest_record_id: UUID | None = None
    records: list[ProjectChatRecordResponse] = Field(default_factory=list)


class ProjectChatConversationPage(BaseModel):
    items: list[ProjectChatConversationResponse]
    next_cursor: str | None = None
    has_more: bool


class ProjectChatConversationDeleteResponse(BaseModel):
    conversation_id: UUID
    deleted_count: int
    deleted_at: datetime


class ProjectChatFeedbackPayload(BaseModel):
    evaluation: Literal["correct", "needs_revision", "not_evaluated"]
    revision_suggestion: str | None = Field(default=None, max_length=4000)


class IntegrationClientCreatePayload(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    project_ids: list[UUID] = Field(default_factory=list)
    contact_name: str | None = Field(default=None, max_length=255)
    contact_email: str | None = Field(default=None, max_length=320)
    contact_department: str | None = Field(default=None, max_length=255)
    valid_from: datetime | None = None
    expires_at: datetime | None = None
    requests_per_minute: int | None = Field(default=60, ge=1, le=10000)


class IntegrationClientUpdatePayload(BaseModel):
    lock_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    contact_name: str | None = Field(default=None, max_length=255)
    contact_email: str | None = Field(default=None, max_length=320)
    contact_department: str | None = Field(default=None, max_length=255)
    valid_from: datetime | None = None
    expires_at: datetime | None = None
    requests_per_minute: int | None = Field(default=None, ge=1, le=10000)


class IntegrationClientLifecyclePayload(BaseModel):
    lock_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class IntegrationClientProjectScopesPayload(BaseModel):
    lock_version: int = Field(ge=1)
    project_ids: list[UUID] = Field(default_factory=list)


class IntegrationClientResponse(ORMModel):
    id: UUID
    name: str
    description: str | None
    status: str
    effective_status: str
    api_key_prefix: str
    api_key_version: int
    contact_name: str | None
    contact_email: str | None
    contact_department: str | None
    valid_from: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None
    revocation_reason: str | None
    requests_per_minute: int | None = None
    project_ids: list[UUID] = Field(default_factory=list)
    last_used_at: datetime | None
    last_used_project_id: UUID | None
    success_count: int
    failure_count: int
    lock_version: int
    created_at: datetime
    updated_at: datetime


class IntegrationClientCreateResponse(IntegrationClientResponse):
    api_key: str


class IntegrationClientPage(BaseModel):
    items: list[IntegrationClientResponse]
    next_cursor: str | None = None
    has_more: bool


class IntegrationClientUsageItem(BaseModel):
    id: UUID
    project_id: UUID
    result: str
    http_status: int
    response_mode: str
    end_user_employee_id: str
    retrieval_status: str | None
    latency_ms: int | None
    error_code: str | None
    created_at: datetime


class IntegrationClientUsageSummary(BaseModel):
    client_id: UUID
    success_count: int
    failure_count: int
    last_used_at: datetime | None
    recent_requests: list[IntegrationClientUsageItem] = Field(default_factory=list)


class PublicApiEndUser(BaseModel):
    employee_id: str = Field(min_length=1, max_length=100)
    employee_name: str | None = Field(default=None, max_length=255)
    department: str | None = Field(default=None, max_length=255)


class PublicApiChatPayload(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    end_user: PublicApiEndUser
    top_k: int | None = Field(default=None, ge=1, le=20)  # CHG-486 TOPKP486-003
    top_p: float | None = Field(default=None, ge=0.1, le=1.0)


class PublicApiFeedbackPayload(BaseModel):
    feedback: Literal["good", "bad"]
    comment: str | None = Field(default=None, max_length=4000)
    end_user: PublicApiEndUser


class PublicApiFeedbackResponse(BaseModel):
    feedback_event_id: UUID
    response_id: str  # CHG-434: Open Responses id, resp_<UUID>
    latest_feedback: Literal["good", "bad"]
    comment: str | None
    created_at: datetime


class ValidationRunQuestionPayload(BaseModel):
    input_item_id: UUID | None = None
    question: str = Field(min_length=1, max_length=4000)
    expected_answer: str | None = None
    expected_keywords: list[str] = Field(default_factory=list)
    selected_document_ids: list[UUID] | None = None
    category: str | None = Field(default=None, max_length=100)
    priority: str | None = Field(default=None, max_length=32)
    # CHG-436 MTVAL436-001: rows sharing conversation_key form one multi-turn scenario, in turn order.
    conversation_key: str | None = Field(default=None, max_length=100)
    turn: int | None = Field(default=None, ge=1)


class ValidationRunCreatePayload(BaseModel):
    uploaded_file_name: str | None = Field(default=None, max_length=255)
    scope_mode: Literal["published", "document_staging"]
    selected_document_version_ids: list[UUID] | None = None
    questions: list[ValidationRunQuestionPayload] = Field(min_length=1)
    # CHG-486 TOPKP486-003: frozen into the run manifest; None = system settings at creation.
    retrieval_top_k: int | None = Field(default=None, ge=1, le=20)
    retrieval_top_p: float | None = Field(default=None, ge=0.1, le=1.0)
    # The batch whose questions this one asks again: same project and scope, readable by the caller.
    rerun_of_run_id: UUID | None = None


class ValidationRunItemResponse(BaseModel):
    id: UUID
    parent_item_id: UUID | None = None
    attempt: int = 1
    is_current: bool = True
    input_item_id: UUID
    input_ordinal: int
    input_content_hash: str
    question: str
    expected_answer: str | None = None
    expected_keywords: list[str] | None = None
    selected_document_ids: list[UUID] = Field(default_factory=list)
    category: str | None = None
    priority: str | None = None
    answer: str | None = None
    no_answer: bool = False  # the reply says that no sufficient source was found
    citations: list[ProjectChatCitation] = Field(default_factory=list)
    chat_record_id: UUID | None = None
    status: Literal["pending", "running", "passed", "failed", "needs_review", "error", "completed", "skipped", "cancelled", "blocked"]
    score: float | None = None
    evaluation_reason: str | None = None
    error_message: str | None = None
    error_code: str | None = None
    latency_ms: int | None = None
    token_usage: dict[str, Any] | None = None
    retrieval_trace: dict[str, Any] | None = None  # CHG-486 RTRACE486-001
    system_prompt_source: str | None = None
    system_prompt_version_id: UUID | None = None
    system_prompt_content_hash: str | None = None
    system_prompt_layers: list[dict[str, Any]] | None = None
    # CHG-436 MTVAL436-007: scenario membership and the multi-turn context of the answer.
    conversation_key: str | None = None
    turn: int | None = None
    history_turns: int = 0
    rewritten_query: str | None = None
    rewrite_status: Literal["not_needed", "rewritten", "failed"] = "not_needed"


class ValidationScenarioSummary(BaseModel):
    scenario_count: int = 0
    passed_scenario_count: int = 0
    pass_rate: float | None = None


class ValidationRunItemState(BaseModel):
    """CHG-518 API518-001: one current item of a run in the progress view."""
    id: UUID
    status: str


class ValidationRunResponse(BaseModel):
    id: UUID
    project_id: UUID
    uploaded_file_name: str | None = None
    status: Literal["queued", "running", "completed", "partial_failed", "failed", "cancelled"]
    run_scope: str
    selected_document_ids: list[UUID] = Field(default_factory=list)
    # CHG-621 VALSCOPE621-001: "all" = every ready live document when each question runs.
    document_scope: Literal["all", "selected"] = "selected"
    execution_manifest: dict[str, Any] = Field(default_factory=dict)
    execution_manifest_hash: str
    rerun_of_run_id: str | None = None
    max_attempts: int
    total_count: int
    completed_count: int
    failed_count: int
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    items: list[ValidationRunItemResponse] = Field(default_factory=list)
    # Current items per status, without statuses that have none.
    status_counts: dict[str, int] = Field(default_factory=dict)
    scenario_summary: ValidationScenarioSummary | None = None
    # Only in the progress view (view=progress): every current item's id and status; items is empty.
    item_states: list[ValidationRunItemState] | None = None


class ValidationRunPage(BaseModel):
    items: list[ValidationRunResponse]
    next_cursor: str | None = None
    has_more: bool


class ValidationRunItemPage(BaseModel):
    items: list[ValidationRunItemResponse]
    next_cursor: str | None = None
    has_more: bool


class ValidationCancellationResponse(BaseModel):
    validation_run_id: UUID
    status: str
    cancelled_item_count: int
    completed_at: datetime


class ReportMetricCard(BaseModel):
    key: str
    label: str
    value: int | float
    unit: str | None = None


class ReportProjectRankingItem(BaseModel):
    project_id: UUID
    project_name: str
    chat_count: int = 0
    validation_run_count: int = 0
    citation_count: int = 0


class ReportApprovalWeek(BaseModel):
    week_start: datetime
    approved: int = 0
    rejected: int = 0


class ReportApprovalStatsResponse(BaseModel):
    """CHG-495 UIRD-API-003: decisions in the report scope (both review stages)."""
    scope: str
    project_id: UUID | None = None
    date_from: datetime
    date_to: datetime
    completed_count: int
    approved_count: int
    rejected_count: int
    average_wait_seconds: float | None = None
    weekly: list[ReportApprovalWeek] = Field(default_factory=list)


class ReportSummaryResponse(BaseModel):
    topic: str
    date_from: datetime | None = None
    date_to: datetime | None = None
    project_id: UUID | None = None
    scope: str = "owner_projects"
    page: int = 1
    page_size: int = 20
    total_rows: int = 0
    total_pages: int = 0
    metrics: list[ReportMetricCard]
    project_rankings: list[ReportProjectRankingItem] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    status: Literal["live", "empty", "partial"] = "live"
    partial_reasons: list[str] = Field(default_factory=list)
    # Topic `unanswered_questions` only: projects among `rows` where the caller may ask questions.
    askable_project_ids: list[UUID] = Field(default_factory=list)


class ReportScopeOption(BaseModel):
    value: str
    project_count: int


class ReportProjectOption(BaseModel):
    id: UUID
    name: str


class ReportFilterOptionsResponse(BaseModel):
    selected_scope: str
    scopes: list[ReportScopeOption] = Field(default_factory=list)
    projects: list[ReportProjectOption] = Field(default_factory=list)


class NotificationResponse(ORMModel):
    id: UUID
    recipient_user_id: UUID
    project_id: UUID | None
    notification_type: str
    severity: str
    title: str
    message: str
    action_type: str | None
    action_payload: dict[str, Any]
    is_read: bool
    resolved_at: datetime | None
    created_at: datetime

    @computed_field
    @property
    def can_resolve_manual(self) -> bool:
        from app.domain.notifications import notification_resolution_policy
        return notification_resolution_policy(self)[0]

    @computed_field
    @property
    def resolution_block_reason(self) -> str | None:
        from app.domain.notifications import notification_resolution_policy
        return notification_resolution_policy(self)[1]


class NotificationPage(BaseModel):
    items: list[NotificationResponse]
    next_cursor: str | None = None
    has_more: bool


class NotificationCountResponse(BaseModel):
    unread_count: int


class SystemParametersCorePayload(BaseModel):
    max_upload_size_mb: int = Field(strict=True, ge=1, le=10240)
    default_timezone: str = Field(strict=True, min_length=1)
    staging_index_ttl_days: int = Field(strict=True, ge=1, le=3650)
    session_expired_form_draft_ttl_minutes: int = Field(default=30, strict=True)


class SystemParametersPayload(SystemParametersCorePayload):
    # CHG-445 ROUTE445-004
    reference_routing_enabled: bool
    reference_routing_max_documents: int
    reference_expansion_enabled: bool
    reference_expansion_max_chunks: int
    # CHG-450 SUBQ450-004
    subquestion_enabled: bool
    subquestion_max: int
    # CHG-486 TOPKP486-001 / RERANK486-002
    retrieval_top_k: int
    retrieval_top_p: float
    retrieval_rerank_min_score: float
    retrieval_rerank_enabled: bool
    retrieval_rerank_model_id: str | None = None
    # CHG-467 REVROUTE467-005
    approval_owner_fallback_enabled: bool
    ocr_page_max_output_tokens: int
    ocr_request_max_output_tokens: int
    ocr_token_budget_policy: str
    ocr_document_max_tokens: int
    ocr_token_defaults: dict[str, int]
    ocr_token_settings_hash: str
    section_revisions: dict[str, str]
    parameter_defaults: dict[str, Any]
    parameter_metadata: dict[str, Any]
    deployment_max_upload_size_mb: int


class SystemParametersUpdatePayload(SystemParametersCorePayload):
    model_config = ConfigDict(extra="forbid")
    expected_section_revisions: dict[str, str] | None = None
    ocr_page_max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=2147483647)
    ocr_request_max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=2147483647)
    ocr_document_max_tokens: int | None = Field(default=None, strict=True, ge=1, le=2147483647)
    expected_ocr_token_settings_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    reference_routing_enabled: bool | None = Field(default=None, strict=True)
    reference_routing_max_documents: int | None = Field(default=None, strict=True, ge=1, le=50)
    reference_expansion_enabled: bool | None = Field(default=None, strict=True)
    reference_expansion_max_chunks: int | None = Field(default=None, strict=True, ge=0, le=10)
    subquestion_enabled: bool | None = Field(default=None, strict=True)
    subquestion_max: int | None = Field(default=None, strict=True, ge=1, le=5)
    # CHG-486 TOPKP486-001 / RERANK486-002 (also accepted by the section PATCH).
    retrieval_top_k: int | None = Field(default=None, strict=True, ge=1, le=20)
    retrieval_top_p: float | None = Field(default=None, ge=0.1, le=1.0)
    retrieval_rerank_min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    retrieval_rerank_enabled: bool | None = Field(default=None, strict=True)
    retrieval_rerank_model_id: str | None = None
    approval_owner_fallback_enabled: bool | None = Field(default=None, strict=True)

    @model_validator(mode="before")
    @classmethod
    def reject_explicit_null(cls, value):
        if isinstance(value, dict) and any(key in value and value[key] is None for key in
                ("ocr_page_max_output_tokens", "ocr_request_max_output_tokens", "ocr_document_max_tokens")):
            raise ValueError("OCR output settings must be positive integers")
        return value


class UploadConfigResponse(BaseModel):
    max_upload_size_mb: int
    deployment_max_upload_size_mb: int


class OperationComponentStatus(BaseModel):
    name: str
    status: str
    detail_code: str
    checked_at: datetime
    metrics: dict[str, Any] = Field(default_factory=dict)


class OperationRecentError(BaseModel):
    source: str
    action: str
    result: str
    detail_code: str
    created_at: datetime


class OperationsStatusResponse(BaseModel):
    status: str
    generated_at: datetime
    dependencies: list[OperationComponentStatus]
    providers: list[OperationComponentStatus]
    worker: OperationComponentStatus
    queue: OperationComponentStatus
    retrieval: OperationComponentStatus
    recent_errors: list[OperationRecentError] = Field(default_factory=list)


class SessionDraftCreatePayload(BaseModel):
    form_key: str = Field(min_length=1, max_length=120)
    return_path: str = Field(min_length=1, max_length=2048)
    nonce: str = Field(min_length=16, max_length=255)
    payload: dict[str, Any] = Field(default_factory=dict)


class SessionDraftRestorePayload(BaseModel):
    return_path: str = Field(min_length=1, max_length=2048)
    nonce: str = Field(min_length=16, max_length=255)


class SessionDraftCreateResponse(BaseModel):
    draft_id: UUID
    form_key: str
    return_path: str
    expires_at: datetime
    field_count: int


class SessionDraftRestoreResponse(BaseModel):
    draft_id: UUID
    form_key: str
    return_path: str
    payload: dict[str, Any]
    expires_at: datetime


class AIModelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    model_type: str
    provider: str = Field(min_length=1, max_length=100)
    endpoint: str | None = None
    api_key: str | None = None
    api_key_secret_ref: str | None = None
    is_active: bool = True
    is_default: bool = False
    config: dict[str, Any] = Field(default_factory=dict)


class AIModelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    provider: str | None = Field(default=None, min_length=1, max_length=100)
    endpoint: str | None = None
    api_key: str | None = None
    api_key_secret_ref: str | None = None
    clear_credential: bool = False
    credential_clear_confirmation: str | None = None
    is_active: bool | None = None
    is_default: bool | None = None
    config: dict[str, Any] | None = None

    @field_validator("name", "provider", "is_active", "is_default", "config", mode="before")
    @classmethod
    def required_fields_cannot_be_cleared(cls, value: Any) -> Any:
        # Defaults are not validated: omission retains the current field.
        if value is None:
            raise ValueError("Required model field cannot be null")
        return value


class AIModelDeleteRequest(BaseModel):
    confirmation_name: str = Field(min_length=1, max_length=255)
    config_version: int = Field(ge=1)


class AIModelResponse(ORMModel):
    id: UUID
    name: str
    model_type: str
    provider: str
    endpoint: str | None
    api_key_configured: bool
    api_key_secret_ref: str | None
    is_active: bool
    is_default: bool
    config: dict[str, Any]
    config_version: int
    last_test_status: str | None
    last_tested_at: datetime | None
    last_test_fingerprint: str | None = None
    last_test_latency_ms: int | None = None
    last_test_detail_code: str | None = None
    last_test_actor_id: UUID | None = None
    last_test_embedding_dimension: int | None = None  # CHG-425: test response only
    deleted_at: datetime | None = None
    deleted_by: UUID | None = None


class SystemPromptVersionCreate(BaseModel):
    content: str = Field(default="", max_length=8000)
    is_active: bool = True
    change_reason: str | None = Field(default=None, max_length=1000)


class SystemPromptCreate(SystemPromptVersionCreate):
    prompt_scope: Literal["global", "model"]
    model_type: Literal["Chat", "Judge", "Tagging"]  # Tagging: CHG-510 PRMT510-001
    model_id: UUID | None = None


class SystemPromptActivatePayload(BaseModel):
    version_id: UUID | None = None


class SystemPromptVersionResponse(ORMModel):
    id: UUID
    prompt_id: UUID
    version_number: int
    content: str
    content_hash: str
    is_active: bool
    change_reason: str | None = None
    created_by: UUID | None = None
    created_at: datetime


class SystemPromptResponse(ORMModel):
    id: UUID
    prompt_scope: Literal["global", "model", "project"]
    model_type: Literal["Chat", "Judge", "Tagging"]
    model_id: UUID | None = None
    project_id: UUID | None = None  # CHG-510 PRMT510-002
    project_name: str | None = None
    is_active: bool
    current_version_id: UUID | None = None
    current_version_number: int | None = None
    content: str = ""
    content_length: int = 0
    content_hash: str | None = None
    lock_version: int
    created_by: UUID | None = None
    updated_by: UUID | None = None
    created_at: datetime
    updated_at: datetime
    versions: list[SystemPromptVersionResponse] = Field(default_factory=list)


class SystemPromptPreviewRequest(BaseModel):
    """CHG-510 PRMT510-005: assemble the prompt a model would receive, optionally with one unsaved draft layer."""
    model_type: Literal["Chat", "Tagging", "Judge"]
    model_id: UUID | None = None
    project_id: UUID | None = None
    draft_scope: Literal["global", "model", "project"] | None = None
    draft_content: str | None = Field(default=None, max_length=8000)


class SystemPromptTrialRequest(SystemPromptPreviewRequest):
    """CHG-510 PRMT510-006: Chat uses question (and project); Tagging uses text; Judge uses question, answer and expected_answer."""
    question: str | None = Field(default=None, max_length=4000)
    text: str | None = Field(default=None, max_length=12000)
    answer: str | None = Field(default=None, max_length=8000)
    expected_answer: str | None = Field(default=None, max_length=8000)


class SystemPromptPreviewLayer(BaseModel):
    source: str
    order: int
    version_id: UUID | None = None
    content: str
    content_length: int
    content_hash: str
    editable: bool
    is_draft: bool = False


class SystemPromptPreviewResponse(BaseModel):
    model_type: str
    model_id: UUID | None = None
    model_name: str | None = None
    project_id: UUID | None = None
    content: str
    content_length: int
    content_hash: str
    layers: list[SystemPromptPreviewLayer]


class SystemPromptTrialResponse(BaseModel):
    model_type: str
    model_id: UUID
    model_name: str
    model_called: bool
    answer: str | None = None
    citations: list[ProjectChatCitation] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    score: float | None = None
    reason: str | None = None
    token_usage: dict[str, Any] | None = None
    system_prompt_layers: list[dict[str, Any]] = Field(default_factory=list)


class IdentitySyncProviderResultResponse(ORMModel):
    id: UUID
    provider_id: str
    provider_name: str
    provider_vendor: str
    requested_scope: str
    status: str
    user_sync_status: str
    group_sync_status: str
    users_added: int
    users_updated: int
    users_removed: int
    users_failed: int
    users_ignored: int
    user_sync_ignored: bool
    error_code: str | None = None
    started_at: datetime | None
    heartbeat_at: datetime | None
    completed_at: datetime | None


class IdentitySyncRunResponse(ORMModel):
    id: UUID
    source: str
    status: str
    trigger_type: str = "manual"
    requested_scope: str = "people_and_groups"
    phase: str = "queued"
    queued_at: datetime
    started_at: datetime | None
    heartbeat_at: datetime | None
    completed_at: datetime | None
    users_created: int
    users_updated: int
    users_disabled: int
    groups_created: int
    groups_updated: int
    role_memberships_updated: int
    error_message: str | None
    error_code: str | None = None
    attempt: int = 0
    provider_results: list[IdentitySyncProviderResultResponse] = Field(default_factory=list)


class IdentitySyncRunPage(BaseModel):
    items: list[IdentitySyncRunResponse]
    next_cursor: str | None = None
    has_more: bool


class ExternalGroupResponse(ORMModel):
    id: UUID
    source: str
    external_group_id: str
    group_dn: str | None
    group_name: str
    path: str | None
    identity_origin: str
    is_active: bool
    last_synced_at: datetime | None
    member_count: int = 0
    mapped_role_id: UUID | None = None


class ExternalGroupRoleMappingResponse(BaseModel):
    external_group_id: UUID
    role_id: UUID


class RoleExternalGroupMappingUpdate(BaseModel):
    external_group_id: UUID | None = None
    lock_version: int = Field(ge=1)


class RoleExternalGroupMappingResponse(BaseModel):
    role_id: UUID
    external_group_id: UUID | None
    lock_version: int
    derived_member_count: int


class BreakGlassStatusResponse(BaseModel):
    username: str | None
    status: Literal["configured_disabled", "not_configured", "attention_required", "unavailable"]
    detail_code: str
    configured: bool
    enabled: bool | None
    local_account: bool | None
    system_admin_mapped: bool | None
    credential_update_required: bool | None
    required_actions: list[str]
    credential_source: str
    runbook_evidence: str
    alerting_evidence: str
    lifecycle_control: str
    checked_at: datetime


class ChunkReferenceItem(BaseModel):
    """CHG-442 REF442-001..003: one textual reference from a chunk to another document."""
    id: UUID
    chunk_id: UUID
    chunk_index: int | None = None
    raw_text: str
    start_offset: int | None = None
    end_offset: int | None = None
    normalized_name: str
    status: Literal["resolved", "unresolved", "external"]
    target_document_id: UUID | None = None
    target_title: str | None = None
    source: Literal["rule", "manual"]
    relation_type: Literal["references", "supersedes"] = "references"  # CHG-446 SUPER446-003
    is_deleted: bool = False
    lock_version: int


class ChunkReferenceSummary(BaseModel):
    total: int = 0
    resolved: int = 0
    unresolved: int = 0
    external: int = 0


class ChunkReferenceListResponse(BaseModel):
    document_version_id: UUID
    editable: bool
    items: list[ChunkReferenceItem]
    summary: ChunkReferenceSummary


class ChunkReferenceCreatePayload(BaseModel):
    chunk_id: UUID
    raw_text: str = Field(min_length=1, max_length=500)
    target_document_id: UUID | None = None
    external: bool = False
    relation_type: Literal["references", "supersedes"] = "references"  # CHG-446 SUPER446-003


class ChunkReferenceUpdatePayload(BaseModel):
    lock_version: int = Field(ge=1)
    action: Literal["assign", "external", "unresolve"]
    target_document_id: UUID | None = None
