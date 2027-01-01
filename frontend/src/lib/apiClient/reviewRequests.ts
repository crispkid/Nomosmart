// Approval, lifecycle, reference, graph, chat, report and notification requests (split from lib/api.ts, OPT424-038).
import { apiBaseUrl } from "@/lib/oidc";
import { MutationOutcomeUnknown, TransportError } from "@/lib/transportError";
import { apiBlob, apiJson, apiResponseError, type ApiError, type ApiFetch } from "./core";
import { getProject } from "./projectRequests";
import type { DocumentSummary, DocumentUpdateResponse } from "./documentTypes";
import type {
  ApprovalPendingPublishResponse, ApprovalRequestResponse, ApprovalTaskDetail, ApprovalTaskResponse, ApprovalVersionChanges,
  DocumentReferenceImportResponse, LifecycleImpactResponse, PublishResult, ReferenceSourceProjectResponse,
  SwitchActiveVersionPayload
} from "./reviewTypes";
import type {
  NotificationCountResponse, NotificationResponse, ProjectChatConversationDeleteResponse,
  ChatTurnContext, ConversationMode, ProjectChatConversationPage, ProjectChatConversationResponse, ProjectChatQueryResponse,
  ProjectChatRecordResponse, ProjectGraphResponse, ProjectServingStatusResponse, ReportFilterOptionsResponse,
  ReportSummaryResponse, ValidationRunPage, ValidationRunResponse, ChatDocumentPage, DocumentScope
} from "./servingTypes";

export type CursorPage<T> = { items: T[]; has_more: boolean; next_cursor: string | null };
export type ApprovalPendingPublishPage = CursorPage<ApprovalPendingPublishResponse> & { total: number };
export type ApprovalTab = "mine" | "pending" | "history" | "rejected";
export type ApprovalListFilters = {
  project_id?: string; document_id?: string; submitter_id?: string; q?: string; stage?: string; result?: string;
  priority?: string; source_type?: string; date_from?: string; date_to?: string;
  /** CHG-497 DUE497-002: pending list order; "due" = earliest due first. */
  sort?: "due";
  /** CHG-535 PERF535-002: my submissions only; each document's newest submission. */
  latest_only?: "true";
};
export function listApprovalFilterOptions(apiFetch: ApiFetch, filters: { kind: "project" | "submitter"; tab: ApprovalTab; project_id?: string; q?: string }, cursor?: string | null, signal?: AbortSignal) {
  const params = new URLSearchParams({ limit: "20" });
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
  if (cursor) params.set("cursor", cursor);
  return apiJson<CursorPage<{ id: string; label: string }>>(apiFetch, `/approvals/filter-options?${params}`, { signal });
}
function approvalPage<T>(apiFetch: ApiFetch, path: string, cursor?: string | null, result?: string, filters: ApprovalListFilters = {}, signal?: AbortSignal) {
  const params = new URLSearchParams({ limit: "20" });
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
  if (cursor) params.set("cursor", cursor);
  if (result) params.set("result", result);
  return apiJson<CursorPage<T>>(apiFetch, `${path}?${params}`, { signal });
}
export function listPendingApprovalsPage(apiFetch: ApiFetch, cursor?: string | null, filters: ApprovalListFilters = {}, signal?: AbortSignal) { return approvalPage<ApprovalTaskResponse>(apiFetch, "/approvals/pending", cursor, undefined, filters, signal); }
export function listApprovalHistoryPage(apiFetch: ApiFetch, cursor?: string | null, filters: ApprovalListFilters = {}, signal?: AbortSignal) { return approvalPage<ApprovalTaskResponse>(apiFetch, "/approvals/history", cursor, undefined, filters, signal); }
export function listRejectedApprovalsPage(apiFetch: ApiFetch, cursor?: string | null, filters: ApprovalListFilters = {}, signal?: AbortSignal) { return approvalPage<ApprovalTaskResponse>(apiFetch, "/approvals/history", cursor, "rejected", filters, signal); }
export function listMyApprovalSubmissionsPage(apiFetch: ApiFetch, cursor?: string | null, filters: ApprovalListFilters = {}, signal?: AbortSignal) { return approvalPage<ApprovalRequestResponse>(apiFetch, "/approvals/my-submissions", cursor, undefined, filters, signal); }
export async function listPendingApprovals(apiFetch: ApiFetch) { return (await listPendingApprovalsPage(apiFetch)).items; }
export function listPendingPublishApprovalsPage(apiFetch: ApiFetch, cursor?: string | null, signal?: AbortSignal) {
  const params = new URLSearchParams({ limit: "20" });
  if (cursor) params.set("cursor", cursor);
  return apiJson<ApprovalPendingPublishPage>(apiFetch, `/approvals/pending-publish/page?${params}`, { signal });
}
export async function getApprovalTask(apiFetch: ApiFetch, approvalTaskId: string, signal?: AbortSignal) { return apiJson<ApprovalTaskDetail>(apiFetch, `/approvals/${approvalTaskId}`, { signal }); }
/** CHG-495 UIRD-API-004 (M22): what this version changes; 403 approval_read_denied when the reader may not see it. */
export function getApprovalVersionChanges(apiFetch: ApiFetch, approvalTaskId: string, signal?: AbortSignal) { return apiJson<ApprovalVersionChanges>(apiFetch, `/approvals/${approvalTaskId}/changes`, { signal }); }
export async function approveApprovalTask(apiFetch: ApiFetch, approvalTaskId: string, payload: { lock_version: number; comment?: string | null }) {
  return apiJson<ApprovalTaskResponse>(apiFetch, `/approvals/${approvalTaskId}/approve`, { method: "POST", headers: { "content-type": "application/json", "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(payload) });
}
export async function rejectApprovalTask(apiFetch: ApiFetch, approvalTaskId: string, payload: { lock_version: number; comment: string }) {
  return apiJson<ApprovalTaskResponse>(apiFetch, `/approvals/${approvalTaskId}/reject`, { method: "POST", headers: { "content-type": "application/json", "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(payload) });
}
export async function publishDocumentVersion(apiFetch: ApiFetch, versionId: string, payload: { lock_version: number; impact_confirmed?: boolean }) {
  return apiJson<PublishResult>(apiFetch, `/document-versions/${versionId}/publish`, { method: "POST", headers: { "content-type": "application/json", "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(payload) });
}
export async function switchActiveDocumentVersion(apiFetch: ApiFetch, versionId: string, payload: SwitchActiveVersionPayload) {
  return apiJson<PublishResult>(apiFetch, `/document-versions/${versionId}/switch-active`, { method: "POST", headers: { "content-type": "application/json", "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(payload) });
}
export async function getDocumentLifecycleImpact(apiFetch: ApiFetch, projectId: string, documentId: string, status: string) {
  return apiJson<LifecycleImpactResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/lifecycle-impact?status=${encodeURIComponent(status)}`);
}
const IMPACTED_NAMES = 20;
/** DOC-004: the projects that reference this document. Only projects the reader can see have a name; `others` counts the references from the rest. */
export async function getImpactedProjects(apiFetch: ApiFetch, documentId: string, referenceCount?: number): Promise<{ names: string[]; others: number }> {
  const { projects } = await apiJson<{ projects: { target_project_id: string; reference_count: number }[] }>(apiFetch, `/document-reference-events/impacted-projects?source_document_id=${documentId}`);
  const shown = projects.slice(0, IMPACTED_NAMES);
  const names = await Promise.all(shown.map((item) => getProject(apiFetch, item.target_project_id).then((project) => project.name)));
  const listed = shown.reduce((sum, item) => sum + item.reference_count, 0);
  const total = referenceCount ?? projects.reduce((sum, item) => sum + item.reference_count, 0);
  return { names: names.sort(), others: Math.max(0, total - listed) };
}
export async function updateDocumentLifecycle(apiFetch: ApiFetch, projectId: string, documentId: string, payload: { lock_version: number; status: string; impact_confirmed?: boolean; reason?: string | null }) {
  return apiJson<DocumentSummary>(apiFetch, `/projects/${projectId}/documents/${documentId}/lifecycle`, { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function renameDocument(apiFetch: ApiFetch, projectId: string, documentId: string, payload: { lock_version: number; title: string }) {
  return apiJson<DocumentSummary>(apiFetch, `/projects/${projectId}/documents/${documentId}/title`, { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function listProjectReferenceSources(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal) {
  return apiJson<ReferenceSourceProjectResponse[]>(apiFetch, `/projects/${projectId}/reference-sources`, { signal });
}
export async function importProjectDocumentReferences(apiFetch: ApiFetch, projectId: string, payload: { mode: "reference" | "copy"; items: Array<{ source_document_id: string; source_version_id: string; old_version_confirmed?: boolean; title?: string | null }> }) {
  return apiJson<DocumentReferenceImportResponse>(apiFetch, `/projects/${projectId}/document-references/import`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function updateDocumentReferenceVersion(apiFetch: ApiFetch, referenceId: string, payload: { source_version_id: string; old_version_confirmed?: boolean }) {
  return apiJson<DocumentUpdateResponse>(apiFetch, `/document-references/${referenceId}/update`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function getProjectGraph(apiFetch: ApiFetch, projectId: string, nodeLimit = 120, signal?: AbortSignal) {
  return apiJson<ProjectGraphResponse>(apiFetch, `/projects/${projectId}/graph?node_limit=${nodeLimit}`, { signal });
}
export async function getProjectGraphNeighbors(apiFetch: ApiFetch, projectId: string, nodeId: string, nodeLimit = 80) {
  const params = new URLSearchParams({ node_id: nodeId, node_limit: String(nodeLimit) });
  return apiJson<ProjectGraphResponse>(apiFetch, `/projects/${projectId}/graph/neighbors?${params.toString()}`);
}
export async function getDocumentVersionGraph(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, nodeLimit = 120, signal?: AbortSignal) {
  return apiJson<ProjectGraphResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/graph?node_limit=${nodeLimit}`, { signal });
}
/** CHG-621 CHATUI621-001: the summary with the newest LIMIT documents (a paged read; never the whole list). */
export async function getProjectServingStatus(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal, limit = 3) {
  return apiJson<ProjectServingStatusResponse>(apiFetch, `/projects/${projectId}/serving-status?limit=${limit}`, { signal });
}
/** CHG-624 LVLDOC624-001: the live document of VERSIONID, or no item when it is not live. */
export async function getChatDocument(apiFetch: ApiFetch, projectId: string, versionId: string, signal?: AbortSignal) {
  return apiJson<ChatDocumentPage>(apiFetch, `/projects/${projectId}/chat/documents?version_id=${encodeURIComponent(versionId)}`, { signal });
}
type ChatQueryPayload = { question: string; document_version_ids?: string[] | null; scope_mode: "published" | "document_staging"; top_k?: number; top_p?: number; conversation_id?: string | null; conversation_title?: string | null; conversation_mode?: ConversationMode; previous_record_id?: string | null };
type OpenResponsesCitation = ProjectChatQueryResponse["citations"][number];
type OpenResponsesResource = {
  id: string;
  output?: { content?: { text?: string; annotations?: { "nomosmart:citation"?: OpenResponsesCitation }[] }[] }[];
  "nomosmart:answer_status"?: "answered" | "no_answer";
  "nomosmart:conversation"?: { id?: string; title?: string; mode?: ConversationMode };
  "nomosmart:context"?: ChatTurnContext;
  previous_response_id?: string | null;
  "nomosmart:manifest_version_ids"?: string[];
  "nomosmart:selected_document_version_ids"?: string[];
  "nomosmart:document_scope"?: DocumentScope;
  "nomosmart:llm_model_id"?: string | null;
  "nomosmart:latency_ms"?: number | null;
  "nomosmart:prompt_version"?: string | null;
  "nomosmart:system_prompt"?: { source?: string | null; version_id?: string | null; content_hash?: string | null };
};

/** CHG-434: chat test asks through the Open Responses entry `POST /responses` and streams the answer. */
export async function queryProjectChat(apiFetch: ApiFetch, projectId: string, payload: ChatQueryPayload, onDelta?: (answer: string) => void): Promise<ProjectChatQueryResponse> {
  const scope: Record<string, unknown> = { mode: payload.scope_mode };
  if (payload.document_version_ids) scope.document_version_ids = payload.document_version_ids;
  const conversation: Record<string, string> = {};
  if (payload.conversation_id) conversation.id = payload.conversation_id;
  if (payload.conversation_title) conversation.title = payload.conversation_title;
  if (payload.conversation_mode) conversation.mode = payload.conversation_mode;
  const body: Record<string, unknown> = { model: `nomosmart:project/${projectId}`, input: payload.question, stream: true, "nomosmart:scope": scope };
  if (payload.top_k) body["nomosmart:top_k"] = payload.top_k;
  if (payload.top_p) body["nomosmart:top_p"] = payload.top_p;  // CHG-486 TOPKP486-003: per-question K and P; omitted values use the system defaults.
  if (Object.keys(conversation).length) body["nomosmart:conversation"] = conversation;
  if (payload.previous_record_id) body.previous_response_id = `resp_${payload.previous_record_id}`;
  let response: Response;
  try { response = await apiFetch(`${apiBaseUrl()}/responses`, { method: "POST", cache: "no-store", headers: { "content-type": "application/json", accept: "text/event-stream" }, body: JSON.stringify(body) }); }
  catch (error) {
    if (error instanceof TransportError || (error instanceof Error && ["AbortError", "TimeoutError"].includes(error.name))) throw new MutationOutcomeUnknown();
    throw error;
  }
  if (!response.ok) throw await openResponsesError(response);
  if (!response.body) throw new MutationOutcomeUnknown();
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let answer = "";
  for (;;) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const event = parseSseEvent(buffer.slice(0, boundary));
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf("\n\n");
      if (!event) continue;
      if (event.type === "response.output_text.delta" && typeof event.delta === "string") {
        answer += event.delta;
        onDelta?.(answer);
      } else if (event.type === "error") {
        throw streamError(event.error as Record<string, unknown> | undefined, response.status);
      } else if (event.type === "response.completed") {
        return chatQueryResult(event.response as OpenResponsesResource);
      }
    }
    if (done) break;
  }
  throw new MutationOutcomeUnknown();
}

function parseSseEvent(block: string): Record<string, unknown> | null {
  const data = block.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trimStart()).join("\n");
  if (!data || data === "[DONE]") return null;
  try { return JSON.parse(data) as Record<string, unknown>; } catch { return null; }
}

function streamError(error: Record<string, unknown> | undefined, status: number): ApiError {
  const result = new Error(String(error?.message || "Chat request failed")) as ApiError;
  result.status = status >= 400 ? status : 502;
  result.code = String(error?.code || "api_error");
  result.details = { param: error?.param ?? null };
  return result;
}

async function openResponsesError(response: Response): Promise<ApiError> {
  const body = await response.clone().json().catch(() => ({})) as { error?: Record<string, unknown>; "nomosmart:request_id"?: string };
  if (!body.error || typeof body.error !== "object") return apiResponseError(response);
  const error = streamError(body.error, response.status);
  error.requestId = body["nomosmart:request_id"];
  return error;
}

function chatQueryResult(resource: OpenResponsesResource): ProjectChatQueryResponse {
  const part = resource.output?.[0]?.content?.[0];
  const citations: OpenResponsesCitation[] = [];
  const seen = new Set<string>();
  for (const annotation of part?.annotations ?? []) {
    const citation = annotation["nomosmart:citation"];
    if (citation && !seen.has(citation.chunk_id)) { seen.add(citation.chunk_id); citations.push(citation); }
  }
  const prompt = resource["nomosmart:system_prompt"];
  return {
    chat_record_id: resource.id.replace(/^resp_/, ""),
    conversation_id: resource["nomosmart:conversation"]?.id ?? null,
    conversation_title: resource["nomosmart:conversation"]?.title ?? null,
    answer: part?.text ?? "",
    citations,
    manifest_version_ids: resource["nomosmart:manifest_version_ids"] ?? [],
    selected_version_ids: resource["nomosmart:selected_document_version_ids"] ?? [],
    document_scope: resource["nomosmart:document_scope"],
    status: resource["nomosmart:answer_status"],
    retrieval_strategy: "hybrid",
    prompt_version: resource["nomosmart:prompt_version"] ?? null,
    system_prompt_source: prompt?.source ?? null,
    system_prompt_version_id: prompt?.version_id ?? null,
    previous_response_id: resource.previous_response_id?.replace(/^resp_/, "") ?? null,
    conversation_mode: resource["nomosmart:conversation"]?.mode,
    context: resource["nomosmart:context"],
  };
}
export async function listProjectChatConversationPage(apiFetch: ApiFetch, projectId: string, options?: { scope_mode?: "published" | "document_staging"; document_version_id?: string; q?: string; cursor?: string; signal?: AbortSignal }) {
  const params = new URLSearchParams();
  params.set("scope_mode", options?.scope_mode ?? "published");
  if (options?.document_version_id) params.set("document_version_id", options.document_version_id);
  if (options?.q) params.set("q", options.q);
  if (options?.cursor) params.set("cursor", options.cursor);
  const query = params.toString();
  const page = await apiJson<ProjectChatConversationPage>(apiFetch, `/projects/${projectId}/chat/conversations${query ? `?${query}` : ""}`, { signal: options?.signal });
  return page;
}
export async function getProjectChatConversation(apiFetch: ApiFetch, projectId: string, conversationId: string, options?: { scope_mode?: "published" | "document_staging"; document_version_id?: string }) {
  const params = new URLSearchParams();
  params.set("scope_mode", options?.scope_mode ?? "published");
  if (options?.document_version_id) params.set("document_version_id", options.document_version_id);
  const query = params.toString();
  return apiJson<ProjectChatConversationResponse>(apiFetch, `/projects/${projectId}/chat/conversations/${conversationId}${query ? `?${query}` : ""}`);
}
export async function downloadProjectChatConversationCsv(apiFetch: ApiFetch, projectId: string, conversationId: string, options?: { scope_mode?: "published" | "document_staging"; document_version_id?: string }) {
  const params = new URLSearchParams();
  params.set("scope_mode", options?.scope_mode ?? "published");
  if (options?.document_version_id) params.set("document_version_id", options.document_version_id);
  return apiBlob(apiFetch, `/projects/${projectId}/chat/conversations/${conversationId}/export.csv?${params.toString()}`);
}
export async function deleteProjectChatConversation(apiFetch: ApiFetch, projectId: string, conversationId: string, options?: { scope_mode?: "published" | "document_staging"; document_version_id?: string }) {
  const params = new URLSearchParams({ scope_mode: options?.scope_mode ?? "published" });
  if (options?.document_version_id) params.set("document_version_id", options.document_version_id);
  return apiJson<ProjectChatConversationDeleteResponse>(apiFetch, `/projects/${projectId}/chat/conversations/${conversationId}?${params.toString()}`, { method: "DELETE" });
}
export async function updateProjectChatFeedback(apiFetch: ApiFetch, projectId: string, recordId: string, payload: { evaluation: "correct" | "needs_revision" | "not_evaluated"; revision_suggestion?: string | null }) {
  return apiJson<ProjectChatRecordResponse>(apiFetch, `/projects/${projectId}/chat/records/${recordId}/feedback`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function createProjectChatValidationRun(apiFetch: ApiFetch, projectId: string, payload: { uploaded_file_name?: string | null; rerun_of_run_id?: string | null; scope_mode: "published" | "document_staging"; selected_document_version_ids?: string[] | null; questions: { input_item_id?: string | null; question: string; expected_answer?: string | null; expected_keywords?: string[]; selected_document_ids?: string[] | null; category?: string | null; priority?: string | null; conversation_key?: string | null; turn?: number | null }[]; retrieval_top_k?: number; retrieval_top_p?: number }) {
  return apiJson<ValidationRunResponse>(apiFetch, `/projects/${projectId}/chat/validation-runs`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function getProjectChatValidationRun(apiFetch: ApiFetch, projectId: string, runId: string, signal?: AbortSignal) {
  return apiJson<ValidationRunResponse>(apiFetch, `/projects/${projectId}/chat/validation-runs/${runId}`, { signal });
}
// CHG-518 API518-001: run state with every current item's id and status, without item content.
export async function getProjectChatValidationRunProgress(apiFetch: ApiFetch, projectId: string, runId: string, signal?: AbortSignal) {
  return apiJson<ValidationRunResponse>(apiFetch, `/projects/${projectId}/chat/validation-runs/${runId}?view=progress`, { signal });
}
// CHG-518 API518-001: the full content of up to 50 chosen items of a run.
export async function getProjectChatValidationRunItems(apiFetch: ApiFetch, projectId: string, runId: string, itemIds: string[], signal?: AbortSignal) {
  const query = new URLSearchParams({ item_ids: itemIds.join(",") });
  return apiJson<{ items: ValidationRunResponse["items"] }>(apiFetch, `/projects/${projectId}/chat/validation-runs/${runId}/items?${query}`, { signal });
}
/** The caller's own validation runs of one scope, newest first, without items. */
export async function listProjectChatValidationRuns(apiFetch: ApiFetch, projectId: string, options: { scope_mode: "published" | "document_staging"; document_version_id?: string; cursor?: string; signal?: AbortSignal }) {
  const params = new URLSearchParams({ scope_mode: options.scope_mode });
  if (options.document_version_id) params.set("document_version_id", options.document_version_id);
  if (options.cursor) params.set("cursor", options.cursor);
  return apiJson<ValidationRunPage>(apiFetch, `/projects/${projectId}/chat/validation-runs?${params}`, { signal: options.signal });
}
export async function downloadProjectChatValidationRunCsv(apiFetch: ApiFetch, projectId: string, runId: string) {
  return apiBlob(apiFetch, `/projects/${projectId}/chat/validation-runs/${runId}/export.csv`);
}
export async function cancelProjectChatValidationRun(apiFetch: ApiFetch, projectId: string, runId: string) {
  return apiJson<{ validation_run_id: string; status: ValidationRunResponse["status"]; cancelled_item_count: number }>(apiFetch, `/projects/${projectId}/chat/validation-runs/${runId}/cancel`, { method: "POST" });
}
export async function retryFailedProjectChatValidationItems(apiFetch: ApiFetch, projectId: string, runId: string) {
  return apiJson<ValidationRunResponse>(apiFetch, `/projects/${projectId}/chat/validation-runs/${runId}/retry-failed`, { method: "POST" });
}
type ModelUsageReportFilters = { modelType?: string; usagePurpose?: string; sourceChannel?: string; usageStatus?: string };
type ReportQueryParams = { topic: string; dateFrom?: string; dateTo?: string; scope?: string; projectId?: string | null; page?: number; pageSize?: number } & ModelUsageReportFilters;
export async function getReportFilterOptions(apiFetch: ApiFetch, scope = "owner_projects", signal?: AbortSignal) {
  return apiJson<ReportFilterOptionsResponse>(apiFetch, `/reports/filter-options?scope=${encodeURIComponent(scope)}`, { signal });
}
export async function getReportSummary(apiFetch: ApiFetch, params: ReportQueryParams, signal?: AbortSignal) {
  const query = reportQuery(params);
  return apiJson<ReportSummaryResponse>(apiFetch, `/reports/summary?${query}`, { signal });
}
export async function downloadReportCsv(apiFetch: ApiFetch, params: ReportQueryParams & { locale?: string }) {
  const query = reportQuery(params);
  return apiBlob(apiFetch, `/reports/export.csv?${query}`);
}
/** A report day is the user's own day, so the local time carries the browser's UTC offset (the API reads a time without one as UTC). */
function localDateTime(date: string, time: string) {
  const offset = -new Date(`${date}T${time}`).getTimezoneOffset();
  const sign = offset >= 0 ? "+" : "-";
  const hours = String(Math.floor(Math.abs(offset) / 60)).padStart(2, "0");
  const minutes = String(Math.abs(offset) % 60).padStart(2, "0");
  return `${date}T${time}${sign}${hours}:${minutes}`;
}
/** CHG-495 UIRD-API-003: approved and returned decisions in the report scope, with weekly buckets (Monday, UTC). */
export type ReportApprovalStatsResponse = {
  scope: string; project_id: string | null; date_from: string; date_to: string;
  completed_count: number; approved_count: number; rejected_count: number; average_wait_seconds: number | null;
  weekly: Array<{ week_start: string; approved: number; rejected: number }>;
};
export async function getReportApprovalStats(apiFetch: ApiFetch, params: Pick<ReportQueryParams, "dateFrom" | "dateTo" | "projectId" | "scope">, signal?: AbortSignal) {
  const query = new URLSearchParams();
  if (params.dateFrom) query.set("date_from", localDateTime(params.dateFrom, "00:00:00"));
  if (params.dateTo) query.set("date_to", localDateTime(params.dateTo, "23:59:59"));
  if (params.projectId && params.projectId !== "all") query.set("project_id", params.projectId);
  if (params.scope) query.set("scope", params.scope);
  return apiJson<ReportApprovalStatsResponse>(apiFetch, `/reports/approval-stats?${query.toString()}`, { signal });
}
function reportQuery(params: ReportQueryParams & { locale?: string }) {
  const query = new URLSearchParams({ topic: params.topic });
  if (params.dateFrom) query.set("date_from", localDateTime(params.dateFrom, "00:00:00"));
  if (params.dateTo) query.set("date_to", localDateTime(params.dateTo, "23:59:59"));
  if (params.projectId && params.projectId !== "all") query.set("project_id", params.projectId);
  if (params.scope) query.set("scope", params.scope);
  if (params.page) query.set("page", String(params.page));
  if (params.pageSize) query.set("page_size", String(params.pageSize));
  if (params.locale) query.set("locale", params.locale);
  if (params.modelType) query.set("model_type", params.modelType);
  if (params.usagePurpose) query.set("usage_purpose", params.usagePurpose);
  if (params.sourceChannel) query.set("source_channel", params.sourceChannel);
  if (params.usageStatus) query.set("usage_status", params.usageStatus);
  return query.toString();
}
type NotificationPage = { items: NotificationResponse[]; has_more: boolean; next_cursor: string | null };
export async function listNotificationPage(apiFetch: ApiFetch, filters: { resolved?: boolean; cursor?: string } = {}) {
  const query = new URLSearchParams();
  if (filters.resolved !== undefined) query.set("resolved", String(filters.resolved));
  if (filters.cursor) query.set("cursor", filters.cursor);
  return apiJson<NotificationPage>(apiFetch, `/notifications${query.size ? `?${query}` : ""}`);
}
export async function getNotificationUnreadCount(apiFetch: ApiFetch, signal?: AbortSignal) { return apiJson<NotificationCountResponse>(apiFetch, "/notifications/unread-count", { signal }); }
export async function markNotificationRead(apiFetch: ApiFetch, notificationId: string) { return apiJson<NotificationResponse>(apiFetch, `/notifications/${notificationId}/read`, { method: "POST" }); }
export async function markAllNotificationsRead(apiFetch: ApiFetch) { return apiJson<NotificationCountResponse>(apiFetch, "/notifications/read-all", { method: "POST" }); }
export async function resolveNotification(apiFetch: ApiFetch, notificationId: string) { return apiJson<NotificationResponse>(apiFetch, `/notifications/${notificationId}/resolve`, { method: "POST" }); }
