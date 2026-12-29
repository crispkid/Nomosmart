// Session, project, integration client, member, document and knowledge requests (split from lib/api.ts, OPT424-038).
import { apiBaseUrl } from "@/lib/oidc";
import { apiBlob, apiJson, apiResponseError, type ApiFetch } from "./core";
import type {
  DataSourceConnectionPayload, DataSourceConnectionTestResponse, DataSourceCreateResponse, DataSyncRunResponse,
  DocumentCounts, DocumentDuplicateMatch, DocumentPage, DocumentPageFilters, DocumentSummary, DocumentUpdateResponse, DocumentUploadResponse, PipelineRunDetail, PipelineSummary
} from "./documentTypes";
import type { DataSourceConnectionOptions } from "./identityTypes";
import type {
  IntegrationClientCreateResponse, IntegrationClientPage, IntegrationClientPayload, IntegrationClientResponse,
  ProjectArchiveImpactResponse, ProjectCreatePayload, ProjectListOptions, ProjectListPage,
  ProjectMemberCandidatePage, ProjectMemberResponse, ProjectMemberUpdatePayload, ProjectResponse, ProjectStatusCounts, ProjectUpdatePayload
} from "./projectTypes";
import type { ApprovalRequestResponse, ApprovalSummary, KnowledgeDetailResponse, SubmissionEvidenceResponse } from "./reviewTypes";
import type { SessionDraftRestoreResponse } from "./servingTypes";
export async function restoreSessionDraft(apiFetch: ApiFetch, draftId: string, payload: { return_path: string; nonce: string }) { return apiJson<SessionDraftRestoreResponse>(apiFetch, `/auth/session-drafts/${draftId}/restore`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function discardSessionDraft(apiFetch: ApiFetch, draftId: string, payload: { return_path: string; nonce: string }) { return apiJson<{ status: string }>(apiFetch, `/auth/session-drafts/${draftId}/discard`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function listProjectsPage(apiFetch: ApiFetch, options: ProjectListOptions = {}): Promise<ProjectListPage> {
  const params = new URLSearchParams({
    status: options.status ?? "active",
    sort: options.sort ?? "updated_desc",
    offset: String(options.offset ?? 0),
    limit: String(options.limit ?? 12)
  });
  if (options.q?.trim()) params.set("q", options.q.trim());
  for (const role of options.roles ?? []) params.append("role", role);
  if (options.modelState) params.set("model_state", options.modelState);
  if (options.pdfModelState) params.set("pdf_model_state", options.pdfModelState);
  for (const status of options.derivedStatus ?? []) params.append("derived_status", status);
  const response = await apiFetch(`${apiBaseUrl()}/projects?${params.toString()}`, { cache: "no-store", signal: options.signal });
  if (!response.ok) {
    throw await apiResponseError(response);
  }
  const items = await response.json() as ProjectResponse[];
  const header = response.headers.get("X-Total-Count");
  const total = Number(header);
  if (!Array.isArray(items) || header === null || !/^\d+$/.test(header) || !Number.isSafeInteger(total)) throw new Error("pagination_metadata_invalid");
  return { items, total };
}
/** CHG-486 RERANK486-004: the project rerank switch (Project Owners change it; members see it). */
export type ProjectRetrievalSettings = { rerank_enabled: boolean; rerank_available: boolean; can_edit: boolean; retrieval_top_k: number; retrieval_top_p: number };
export async function getProjectRetrievalSettings(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal) { return apiJson<ProjectRetrievalSettings>(apiFetch, `/projects/${projectId}/retrieval-settings`, { signal }); }
export async function updateProjectRetrievalSettings(apiFetch: ApiFetch, projectId: string, rerankEnabled: boolean) { return apiJson<ProjectRetrievalSettings>(apiFetch, `/projects/${projectId}/retrieval-settings`, { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify({ rerank_enabled: rerankEnabled }) }); }
export async function getProject(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal) { return apiJson<ProjectResponse>(apiFetch, `/projects/${projectId}`, { signal }); }
/** CHG-495 UIRD-API-002: visible projects per derived status, for the project list chips and header. */
export async function getProjectStatusCounts(apiFetch: ApiFetch, signal?: AbortSignal) { return apiJson<ProjectStatusCounts>(apiFetch, "/projects/status-counts", { signal }); }
/** Project Owners update the project's name and description (CHG-495 M14 settings tab). */
export async function updateProject(apiFetch: ApiFetch, projectId: string, payload: ProjectUpdatePayload) { return apiJson<ProjectResponse>(apiFetch, `/projects/${projectId}`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function createProject(apiFetch: ApiFetch, payload: ProjectCreatePayload) { return apiJson<ProjectResponse>(apiFetch, "/projects", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function getProjectArchiveImpact(apiFetch: ApiFetch, projectId: string) { return apiJson<ProjectArchiveImpactResponse>(apiFetch, `/projects/${projectId}/archive-impact`); }
export async function archiveProject(apiFetch: ApiFetch, projectId: string, payload: { lock_version: number; confirmation_name: string }) { return apiJson<ProjectResponse>(apiFetch, `/projects/${projectId}/archive`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function retryProjectArchiveCleanup(apiFetch: ApiFetch, projectId: string) { return apiJson<ProjectResponse>(apiFetch, `/projects/${projectId}/archive-cleanup/retry`, { method: "POST" }); }
export async function listIntegrationClientsPage(apiFetch: ApiFetch, options: { name?: string; cursor?: string; limit?: number; signal?: AbortSignal } = {}) {
  const params = new URLSearchParams({ limit: String(options.limit ?? 20) });
  if (options.name?.trim()) params.set("name", options.name.trim());
  if (options.cursor) params.set("cursor", options.cursor);
  return apiJson<IntegrationClientPage>(apiFetch, `/integration-clients?${params}`, { signal: options.signal });
}
export async function getIntegrationClient(apiFetch: ApiFetch, id: string) { return apiJson<IntegrationClientResponse>(apiFetch, `/integration-clients/${id}`); }
export async function getDataSourceConnectionOptions(apiFetch: ApiFetch, projectId: string) { return apiJson<DataSourceConnectionOptions>(apiFetch, `/projects/${projectId}/data-sources/connection-options`); }
export async function createIntegrationClient(apiFetch: ApiFetch, payload: IntegrationClientPayload) { return apiJson<IntegrationClientCreateResponse>(apiFetch, "/integration-clients", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function updateIntegrationClient(apiFetch: ApiFetch, clientId: string, payload: Partial<IntegrationClientPayload> & { lock_version: number }) { return apiJson<IntegrationClientResponse>(apiFetch, `/integration-clients/${clientId}`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function replaceIntegrationClientProjectScopes(apiFetch: ApiFetch, clientId: string, payload: { lock_version: number; project_ids: string[] }) { return apiJson<IntegrationClientResponse>(apiFetch, `/integration-clients/${clientId}/project-scopes`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function rotateIntegrationClientKey(apiFetch: ApiFetch, clientId: string, payload: { lock_version: number; reason?: string | null }) { return apiJson<IntegrationClientCreateResponse>(apiFetch, `/integration-clients/${clientId}/keys/rotate`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function activateIntegrationClient(apiFetch: ApiFetch, clientId: string, payload: { lock_version: number; reason?: string | null }) { return apiJson<IntegrationClientResponse>(apiFetch, `/integration-clients/${clientId}/activate`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function deactivateIntegrationClient(apiFetch: ApiFetch, clientId: string, payload: { lock_version: number; reason?: string | null }) { return apiJson<IntegrationClientResponse>(apiFetch, `/integration-clients/${clientId}/deactivate`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function revokeIntegrationClient(apiFetch: ApiFetch, clientId: string, payload: { lock_version: number; reason?: string | null }) { return apiJson<IntegrationClientResponse>(apiFetch, `/integration-clients/${clientId}/revoke`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) }); }
export async function listProjectMembers(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal) { return apiJson<ProjectMemberResponse[]>(apiFetch, `/projects/${projectId}/members`, { signal }); }
export async function searchProjectMemberCandidates(apiFetch: ApiFetch, projectId: string, query: string, signal?: AbortSignal) {
  const params = new URLSearchParams({ q: query.trim(), offset: "0", limit: "20" });
  return apiJson<ProjectMemberCandidatePage>(apiFetch, `/projects/${projectId}/member-candidates?${params.toString()}`, { signal });
}
export async function replaceProjectMember(apiFetch: ApiFetch, projectId: string, userId: string, payload: ProjectMemberUpdatePayload) {
  return apiJson<ProjectMemberResponse[]>(apiFetch, `/projects/${projectId}/members/${userId}`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function removeProjectMember(apiFetch: ApiFetch, projectId: string, userId: string, lockVersion: number) {
  return apiJson<ProjectResponse>(apiFetch, `/projects/${projectId}/members/${userId}?lock_version=${lockVersion}`, { method: "DELETE" });
}
export async function listProjectDocumentsPage(apiFetch: ApiFetch, projectId: string, filters: DocumentPageFilters = {}, signal?: AbortSignal) {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(filters)) if (value) params.set(name, String(value));
  return apiJson<DocumentPage>(apiFetch, `/projects/${projectId}/documents/page?${params}`, { signal });
}
/** The named documents of the project; deleted ones and those of other projects are left out. */
export async function readProjectDocuments(apiFetch: ApiFetch, projectId: string, documentIds: string[], signal?: AbortSignal) {
  const groups: string[][] = [];
  for (let index = 0; index < documentIds.length; index += 50) groups.push(documentIds.slice(index, index + 50));
  const pages = await Promise.all(groups.map((ids) => apiJson<DocumentPage>(apiFetch,
    `/projects/${projectId}/documents/page?${new URLSearchParams(ids.map((id) => ["document_id", id]))}`, { signal })));
  return pages.flatMap((page) => page.items);
}
export async function getProjectDocumentCounts(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal) {
  return apiJson<DocumentCounts>(apiFetch, `/projects/${projectId}/documents/summary`, { signal });
}
export async function uploadProjectDocuments(apiFetch: ApiFetch, projectId: string, files: File[], options: { ocrModelId?: string | null; startExtraction?: boolean } = {}) {
  const form = new FormData();
  for (const file of files) form.append("files", file);
  if (options.ocrModelId) form.append("ocr_model_id", options.ocrModelId);
  if (options.startExtraction) form.append("start_extraction", "true");
  return apiJson<DocumentUploadResponse>(apiFetch, `/projects/${projectId}/documents/upload`, {
    method: "POST",
    headers: { "Idempotency-Key": crypto.randomUUID() },
    body: form
  });
}
export async function updateProjectDocumentFile(apiFetch: ApiFetch, projectId: string, documentId: string, file: File, options: { ocrModelId?: string | null } = {}) {
  const form = new FormData();
  form.append("files", file);
  if (options.ocrModelId) form.append("ocr_model_id", options.ocrModelId);
  return apiJson<DocumentUpdateResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/update-file`, { method: "POST", body: form });
}
export async function testDataSourceConnection(apiFetch: ApiFetch, projectId: string, payload: DataSourceConnectionPayload) {
  return apiJson<DataSourceConnectionTestResponse>(apiFetch, `/projects/${projectId}/data-sources/test-connection`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function createDataSource(apiFetch: ApiFetch, projectId: string, payload: DataSourceConnectionPayload) {
  return apiJson<DataSourceCreateResponse>(apiFetch, `/projects/${projectId}/data-sources`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function queueDataSourceSync(apiFetch: ApiFetch, projectId: string, dataSourceId: string) {
  return apiJson<DataSyncRunResponse>(apiFetch, `/projects/${projectId}/data-sources/${dataSourceId}/sync`, { method: "POST" });
}
export async function listDataSourceSyncRuns(apiFetch: ApiFetch, projectId: string, dataSourceId: string, signal?: AbortSignal) {
  return apiJson<DataSyncRunResponse[]>(apiFetch, `/projects/${projectId}/data-sources/${dataSourceId}/sync-runs`, { signal });
}
export async function startDocumentExtraction(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, payload: { ocr_model_id?: string | null }) {
  return apiJson<{ document: DocumentSummary; pipeline: PipelineSummary }>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/extract`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function getPipelineDetail(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, pipelineId: string, signal?: AbortSignal) {
  return apiJson<PipelineRunDetail>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/pipelines/${pipelineId}`, { signal });
}
/** The named runs in one request; runs of deleted documents and of other projects are left out. More than 100 are read
 * in groups, so the address stays within the 8 KB a proxy accepts. */
export async function getPipelineDetails(apiFetch: ApiFetch, projectId: string, pipelineIds: string[], signal?: AbortSignal) {
  const groups: string[][] = [];
  for (let index = 0; index < pipelineIds.length; index += 100) groups.push(pipelineIds.slice(index, index + 100));
  const lists = await Promise.all(groups.map((ids) => apiJson<{ items: PipelineRunDetail[] }>(apiFetch,
    `/projects/${projectId}/documents/pipelines?${new URLSearchParams(ids.map((id) => ["pipeline_id", id]))}`, { signal })));
  return lists.flatMap((list) => list.items);
}
export async function getKnowledgeDetail(apiFetch: ApiFetch, projectId: string, documentId: string, signal?: AbortSignal) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/knowledge`, { signal });
}
export async function createManualChunk(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, payload: { content: string; view_mode: "original" | "markdown"; source_anchor: string; start_offset: number; end_offset: number; offset_unit: "unicode_code_point"; offset_scope: "canonical_markdown" | "source_anchor"; lock_version: number }) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/chunks/manual`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
}
export async function deleteKnowledgeChunk(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, chunkId: string, lockVersion: number) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/chunks/${chunkId}?lock_version=${lockVersion}`, { method: "DELETE" });
}
export async function addChunkTag(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, chunkId: string, tagText: string) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/chunks/${chunkId}/tags`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ tag_text: tagText }) });
}
export async function deleteChunkTag(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, chunkId: string, tagId: string) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/chunks/${chunkId}/tags/${tagId}`, { method: "DELETE" });
}
export async function autoTagChunk(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, chunkId: string) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/chunks/${chunkId}/tags/auto`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ max_tags: 5 }) });
}
export async function addDocumentTag(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, tagText: string) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/tags`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ tag_text: tagText }) });
}
export async function deleteDocumentTag(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, tagId: string) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/tags/${tagId}`, { method: "DELETE" });
}
export async function autoTagDocument(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string) {
  return apiJson<KnowledgeDetailResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/tags/auto`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ max_tags: 5 }) });
}
export async function getKnowledgeArtifactBlob(apiFetch: ApiFetch, path: string, signal?: AbortSignal) {
  return apiBlob(apiFetch, path, { signal });
}
export async function retryPipelineStep(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, pipelineId: string, stepName: string) {
  return apiJson<PipelineRunDetail>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/pipelines/${pipelineId}/retry`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ step_name: stepName }) });
}
export async function getDocumentVersionSubmissionEvidence(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, signal?: AbortSignal) {
  return apiJson<SubmissionEvidenceResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/submission-evidence`, { signal });
}
export async function submitDocumentVersionReview(apiFetch: ApiFetch, projectId: string, documentId: string, versionId: string, payload: { evidence_revision: string; lock_version: number; owner_user_id?: string | null }) {
  return apiJson<ApprovalRequestResponse>(apiFetch, `/projects/${projectId}/documents/${documentId}/versions/${versionId}/submit-review`, { method: "POST", headers: { "content-type": "application/json", "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify(payload) });
}
export async function getApprovalSummary(apiFetch: ApiFetch) { return apiJson<ApprovalSummary>(apiFetch, "/approvals/summary"); }

/** CHG-497 DUP497-001: same-content versions in this project for up to 50 content hashes. */
export async function checkDocumentDuplicates(apiFetch: ApiFetch, projectId: string, sha256: string[], signal?: AbortSignal) {
  return apiJson<{ matches: DocumentDuplicateMatch[] }>(apiFetch, `/projects/${projectId}/documents/duplicate-check`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ sha256 }), signal });
}
