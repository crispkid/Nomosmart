// Approval, knowledge detail, document layout and reference types (split from lib/api.ts, OPT424-038).
import type { DocumentSummary, DocumentVersionSummary, PipelineRunDetail } from "./documentTypes";
import type { ProjectChatCitation } from "./servingTypes";

export type ApprovalTaskResponse = {
  id: string;
  approval_request_id: string;
  project_id: string;
  project_name: string | null;
  document_id: string;
  document_title: string | null;
  document_version_id: string;
  version_label: string | null;
  submitter_id: string;
  submitter_given_name: string | null;
  submitter_family_name: string | null;
  submitter_name: string | null;
  submitter_email: string | null;
  priority: string;
  source_type: string | null;
  assignee_user_id: string | null;
  original_manager_user_id?: string | null;
  review_stage: string;
  review_route?: "manager" | "delegate" | "project_owner_fallback";
  review_route_reason?: string | null;
  status: string;
  lock_version: number;
  submitted_at: string;
  /** CHG-497 DUE497-001: pending list only. */
  due_at?: string | null;
  completed_at: string | null;
  created_at: string;
};

export type ApprovalRequestResponse = {
  id: string;
  project_id: string;
  project_name: string | null;
  document_id: string;
  document_title: string | null;
  document_version_id: string;
  version_label: string | null;
  submitter_id: string;
  submitter_given_name: string | null;
  submitter_family_name: string | null;
  submitter_name: string | null;
  submitter_email: string | null;
  owner_user_id: string | null;
  evidence_revision: string | null;
  priority: string;
  source_type: string | null;
  status: string;
  review_route?: "manager" | "delegate" | "project_owner_fallback";
  review_route_reason?: string | null;
  current_task_id: string | null;
  submitted_at: string;
  approved_at: string | null;
  published_at: string | null;
  cancelled_at: string | null;
  created_at: string;
};

export type ApprovalPendingPublishResponse = {
  approval_request_id: string | null;
  approval_task_id: string | null;
  project_id: string;
  project_name: string | null;
  document_id: string;
  document_title: string | null;
  document_version_id: string;
  version_label: string | null;
  version_status: string;
  lock_version: number;
  submitter_id: string | null;
  submitter_given_name: string | null;
  submitter_family_name: string | null;
  submitter_name: string | null;
  submitter_email: string | null;
  approved_at: string | null;
};

type ReviewRecordResponse = {
  id: string;
  review_stage: string;
  reviewer_id: string;
  /** Display name of the person who decided; null when it is not recorded. */
  reviewer_name?: string | null;
  delegated_from_user_id: string | null;
  status: string;
  comment: string | null;
  created_at: string;
};

export type ApprovalChunkEvidence = {
  id: string;
  chunk_index: number;
  title: string | null;
  content: string;
  display_markdown: string | null;
  markdown_content: string | null;
  content_type: string;
  source_mapping: unknown[];
  token_count: number | null;
  confidence_score: number | null;
  lineage_id: string;
  parent_chunk_id: string | null;
  revision: number;
  change_type: string;
  tags: string[];
  tag_details: KnowledgeTagResponse[];
};

export type KnowledgeTagResponse = {
  tag_id: string;
  tag_text: string;
  source: string;
  confidence_score: number | null;
  metadata: Record<string, unknown>;
  created_by: string | null;
  created_at: string;
};

type ApprovalChatEvidence = {
  id: string;
  conversation_id: string;
  conversation_title: string | null;
  scope_mode: string | null;
  document_version_id: string | null;
  selected_document_version_ids: string[];
  question: string;
  answer: string | null;
  reference_docs: ProjectChatCitation[];
  evaluation: string;
  revision_suggestion: string | null;
  created_by: string;
  asked_at: string;
  answered_at: string | null;
};

export type ApprovalTaskDetail = {
  task: ApprovalTaskResponse;
  request: ApprovalRequestResponse;
  document: DocumentSummary;
  version: DocumentVersionSummary;
  latest_version_id: string;
  evidence_stale: boolean;
  read_only: boolean;
  read_only_reason: string | null;
  /** F454-RETURN-01 RET454-003: decisions this user may take; ["reject"] = Project Owner returning for an unavailable reviewer. */
  allowed_decisions?: Array<"approve" | "reject">;
  evidence_revision: string | null;
  evidence_generated_at: string | null;
  evidence_verifiable: boolean;
  evidence_manifest: Record<string, unknown> | null;
  original_file: OriginalFileViewerMetadata | null;
  document_layout: DocumentLayoutArtifact | null;
  source_text: string | null;
  markdown_text: string | null;
  markdown_artifact_status: "available" | "processing" | "missing" | "failed" | "invalid";
  markdown_artifact_reason_code: string | null;
  source_mapping_available: boolean;
  markdown_available_count: number;
  missing_markdown_count: number;
  document_tags: KnowledgeTagResponse[];
  review_records: ReviewRecordResponse[];
  chunks: ApprovalChunkEvidence[];
  chat_records: ApprovalChatEvidence[];
};

export type ExtractionStationState = { station: 1 | 2 | 3 | 4; status: "pending" | "ready" | "confirmed"; confirmed_at: string | null; confirmed_by: string | null };
export type StationReuseSummary = { reused_chunks?: number; new_chunks?: number; manual_kept?: number; manual_dropped?: number; reused_tag_chunks?: number; tagged_chunks?: number; reused_vectors?: number; new_vectors?: number };
export type ChunkReferenceItem = {
  id: string; chunk_id: string; chunk_index: number | null; raw_text: string; start_offset: number | null; end_offset: number | null;
  normalized_name: string; status: "resolved" | "unresolved" | "external"; target_document_id: string | null; target_title: string | null;
  source: "rule" | "manual"; is_deleted: boolean; lock_version: number;
  /** CHG-446 SUPER446-003: the relation kind, a reference or a supersede. */
  relation_type?: "references" | "supersedes";
};
export type ChunkReferenceSummary = { total: number; resolved: number; unresolved: number; external: number };
export type ChunkReferenceListResponse = { document_version_id: string; editable: boolean; items: ChunkReferenceItem[]; summary: ChunkReferenceSummary };

export type KnowledgeDetailResponse = {
  /** CHG-442 four-station extraction; empty for versions processed before stations existed. */
  stations?: ExtractionStationState[];
  current_station?: number | null;
  station_reuse?: StationReuseSummary | null;
  overlapping_chunks?: Record<string, string[]>;
  overlap_group_count?: number;
  staging_retention?: { expires_at: string; ttl_days: number; cleanup_status: string; expired: boolean } | null;
  chat_access?: { mode: "staging" | "published" | "history_only" | "unavailable"; document_version_id: string; query_enabled: boolean; reason_code: string | null } | null;
  document: DocumentSummary;
  version: DocumentVersionSummary;
  pipeline: PipelineRunDetail | null;
  original_file: OriginalFileViewerMetadata | null;
  document_layout: DocumentLayoutArtifact | null;
  source_text: string | null;
  markdown_text: string | null;
  markdown_artifact_status: "available" | "processing" | "missing" | "failed" | "invalid";
  markdown_artifact_reason_code: string | null;
  source_mapping_available: boolean;
  markdown_available_count: number;
  missing_markdown_count: number;
  manual_edit_enabled: boolean;
  content_edit_mode?: "readonly" | "overwrite_candidate" | "create_revision";
  content_edit_reason?: string | null;
  content_update?: import("../documentContentApi").ContentUpdateStatus | null;
  manual_edit_reason: string | null;
  tag_edit_reason?: string | null;
  active_chunk_count: number;
  chunk_artifact_status: "ready" | "queued" | "running" | "failed" | "chunks_required";
  chunk_artifact_error_code?: string | null;
  chunk_artifact_retry_allowed?: boolean | null;
  next_stage_allowed: boolean;
  next_stage_block_reason: string | null;
  document_tags: KnowledgeTagResponse[];
  chunks: ApprovalChunkEvidence[];
};

type SubmissionEvidenceActor = {
  user_id: string;
  given_name: string | null;
  family_name: string | null;
  display_name: string;
  email: string | null;
  department: string | null;
  title: string | null;
};

// CHG-467 REVROUTE467-003: who reviews this submission if it is sent now.
type ReviewRouteMode = "manager" | "project_owner_fallback" | "unavailable";  // CHG-480: no delegate mode
type ReviewRoutePerson = { id: string; display_name: string };
type ReviewRoute = {
  mode: ReviewRouteMode;
  reviewer: ReviewRoutePerson | null;
  original_manager: ReviewRoutePerson | null;
  reason: string | null;
};

export type SubmissionEvidenceResponse = {
  detail: KnowledgeDetailResponse;
  evidence_revision: string;
  lock_version: number;
  generated_at: string;
  next_stage_allowed: boolean;
  block_reasons: string[];
  can_submit_review: boolean;
  creator: SubmissionEvidenceActor | null;
  manager: SubmissionEvidenceActor | null;
  owners: SubmissionEvidenceActor[];
  models: Record<string, { id: string; name: string; type: string; provider: string; config_version: number }>;
  content_type_counts: Record<string, number>;
  chunk_count: number;
  tag_count: number;
  average_confidence: number | null;
  graph: { status?: string; source?: string; node_count?: number; edge_count?: number; chunk_count?: number };
  chat_records: ApprovalChatEvidence[];
  validation_runs: Array<Record<string, unknown>>;
  reference_summary?: Partial<ChunkReferenceSummary>;
  overlap_group_count?: number;
  review_route?: ReviewRoute | null;
};

type DocumentLayoutArtifact = {
  status: "available" | "partial" | "missing" | "failed";
  reason_code: string | null;
  source: string | null;
  layout_version?: string | null;
  pagination?: Record<string, unknown>;
  warnings?: Array<Record<string, unknown>>;
  pages: DocumentLayoutPage[];
};

export type DocumentLayoutPage = {
  page_number: number;
  width: number | null;
  height: number | null;
  blocks: DocumentLayoutBlock[];
};

type DocumentLayoutSourceFragment = {
  fragment_id: string;
  kind: "text" | "table_header" | "table_cell" | "list_item" | "code" | "image";
  ordinal_path: number[];
  start_offset: number;
  end_offset: number;
  offset_unit: "unicode_code_point";
  repeated_context: boolean;
  text_start_offset?: number | null;
  text_end_offset?: number | null;
};

type DocumentLayoutBlock = {
  id: string;
  type: "heading" | "paragraph" | "list" | "table" | "image" | "caption" | "code" | "blockquote" | "horizontal_rule" | "unknown";
  source_anchor: string | null;
  text: string | null;
  inline_markdown?: string | null;
  level: number | null;
  items: string[];
  list_ordered?: boolean | null;
  list_start?: number | null;
  list_items?: DocumentLayoutListItem[];
  table_header?: string[];
  table_header_markdown?: string[];
  rows: string[][];
  rows_markdown?: string[][];
  caption: string | null;
  caption_markdown?: string | null;
  image_source?: string | null;
  code_language?: string | null;
  confidence: number | null;
  bbox: { x: number | null; y: number | null; width: number | null; height: number | null } | null;
  continuation_of?: string | null;
  continuation_index?: number | null;
  continuation_count?: number | null;
  source_start_offset?: number | null;
  source_end_offset?: number | null;
  continuation_text_start?: number | null;
  continuation_text_end?: number | null;
  source_fragments?: DocumentLayoutSourceFragment[];
};

type DocumentLayoutListItem = {
  text: string;
  inline_markdown?: string | null;
  value?: number | null;
  children?: DocumentLayoutListItem[];
  child_lists?: Array<{
    ordered: boolean;
    start: number;
    items: DocumentLayoutListItem[];
  }>;
  continuation?: boolean;
};

export type OriginalFileViewerMetadata = {
  original_file_name: string | null;
  /** CHG-442 REN442-002: save downloads under this name (current document name plus original extension). */
  download_file_name?: string | null;
  extension: string | null;
  mime_type: string | null;
  file_size: number | null;
  viewer_type: "download_only" | "markdown" | "unsupported";
  preview_status: "available" | "pending" | "unavailable" | "failed";
  preview_error_code: string | null;
  original_url: string | null;
  preview_url: string | null;
  download_url: string | null;
  markdown_source_mode: "rendered_original_raw_markdown" | "pipeline_markdown";
};

export type ApprovalSummary = {
  pending_total: number;
  pending_manager_review: number;
  pending_owner_review: number;
  my_submissions: number;
  // CHG-495 UIRD-API-001/003 (additive; absent from older backends).
  pending_overdue?: number;
  pending_overdue_hours?: number;
  completed_last_7_days?: number;
  average_wait_seconds?: number | null;
};

/** CHG-495 UIRD-API-004 (M22): the submitted version against the document's previous published version. */
export type ApprovalVersionChanges = {
  approval_task_id: string;
  document_version_id: string;
  first_submission: boolean;
  previous_version_id?: string | null;
  previous_version_label: string | null;
  text_status: "available" | "unavailable" | "unchanged";
  lines_added: number;
  lines_removed: number;
  text_changes: Array<{ op: "added" | "removed"; text: string }>;
  text_changes_truncated: boolean;
  tags: { added: string[]; removed: string[] };
  references: { added: string[]; removed: string[] };
};

export type PublishResult = {
  document_version_id: string;
  status: string;
  active_manifest_id: string;
  publication_generation: number;
  opensearch_index: string;
  graph_sync_job_id: string;
};

export type SwitchActiveVersionPayload = {
  lock_version: number;
  impact_confirmed: boolean;
  audit_reason: string;
};

export type LifecycleImpactResponse = {
  document_id: string;
  requested_status: string;
  impacted_reference_count: number;
  impacted_active_version_count: number;
  requires_confirmation: boolean;
  /** CHG-452 REVDEL452-002: pending reviews that block deletion. */
  pending_review_count?: number;
};

type DocumentReferenceResponse = {
  id: string;
  target_project_id: string;
  target_document_id: string;
  source_project_id: string;
  source_document_id: string;
  source_version_id: string;
  source_project_name_snapshot: string;
  source_document_name_snapshot: string;
  reference_mode: string;
  status: string;
  created_by: string | null;
  last_synced_at: string | null;
  created_at: string;
  updated_at: string;
};

export type ReferenceSourceVersionResponse = {
  id: string;
  version_label: string;
  status: string;
  is_active: boolean;
  created_at: string;
};

type ReferenceExistingTargetResponse = {
  target_document_id: string;
  target_title: string;
  source_version_label: string;
};

export type ReferenceSourceDocumentResponse = {
  id: string;
  title: string;
  owner: string | null;
  versions: ReferenceSourceVersionResponse[];
  duplicate: ReferenceExistingTargetResponse | null;
};

export type ReferenceSourceProjectResponse = {
  id: string;
  name: string;
  status: string;
  documents: ReferenceSourceDocumentResponse[];
};

export type DocumentReferenceImportResponse = {
  results: Array<{
    status: "created" | "skipped" | "failed";
    document: DocumentSummary | null;
    reference: DocumentReferenceResponse | null;
    error_code: string | null;
    message: string | null;
    error_details?: Record<string, unknown> | null;
  }>;
};
