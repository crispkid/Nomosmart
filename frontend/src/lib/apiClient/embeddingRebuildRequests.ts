// CHG-511: rebuilding a project's vectors when its Embedding model changes (REEMB511-001..011); CHG-610 background estimate.
import { apiJson, type ApiFetch } from "./core";
import type { ProjectModelChangeImpactItem } from "./promptRequests";

export type EmbeddingRebuildConsent = {
  rebuild: boolean;
  estimate_acknowledged: boolean;
  shown_estimate?: Record<string, number> | null;
  /** CHG-610 RBEST610-002: the background estimate the numbers came from. */
  estimate_id?: string | null;
};

export type EmbeddingRebuildDocument = { document_id: string; title: string | null; reason?: string | null };

export type EmbeddingRebuildEstimate = {
  document_count: number;
  version_count: number;
  chunk_count: number;
  estimated_tokens: number;
  estimate_method: string;
  incompatible_documents: EmbeddingRebuildDocument[];
  incompatible_document_count?: number;
  reusable_version_count?: number;
};

/** CHG-610 RBEST610-001: the estimate runs in the background; the dialog asks again until it is ready. */
export type EmbeddingRebuildEstimateJob = {
  id: string;
  status: "queued" | "running" | "ready" | "failed";
  done_versions: number;
  total_versions: number;
  error_code: string | null;
  expires_at: string | null;
};

export type EmbeddingRebuildPlan = {
  required: boolean;
  estimate: EmbeddingRebuildEstimate | null;
  estimate_job: EmbeddingRebuildEstimateJob | null;
  documents_in_review: EmbeddingRebuildDocument[];
  documents_processing: EmbeddingRebuildDocument[];
  other_rebuild_running: boolean;
  other_rebuild_project_name: string | null;
};

export type EmbeddingRebuildRun = {
  id: string;
  project_id: string;
  project_name: string | null;
  status: "queued" | "running" | "succeeded" | "failed";
  from_model_id: string;
  to_model_id: string;
  total_versions: number;
  done_versions: number;
  requested_by_name: string | null;
  request_source: "project_settings" | "system_management";
  queued_at: string;
  started_at: string | null;
  completed_at: string | null;
  error_code: string | null;
  /** CHG-610 RBPROG610-001 */
  phase?: "building" | "switching" | "backfilling" | null;
  filled_chunks?: number;
  total_chunks?: number;
};

export type ProjectEmbeddingRebuildStatus = { running: boolean; latest: EmbeddingRebuildRun | null };

export type EmbeddingChangeProject = {
  id: string;
  name: string;
  llm_model: { id: string; name: string } | null;
  embedding_model: { id: string; name: string } | null;
  document_count: number;
  documents_in_review: number;
  documents_processing: number;
};

export type EmbeddingChangeOverview = { current_run: EmbeddingRebuildRun | null; projects: EmbeddingChangeProject[] };

export type EmbeddingChangeRequest = {
  project_id: string;
  embedding_model_id: string;
  lock_version?: number | null;
  embedding_rebuild_consent?: EmbeddingRebuildConsent | null;
  impact_acknowledged?: boolean;
  acknowledged_impacts?: string[];
};

const json = (body: unknown) => ({ method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

/** Every project member can follow their project's rebuild (REEMB511-004/007). */
export async function getProjectEmbeddingRebuild(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal) {
  return apiJson<ProjectEmbeddingRebuildStatus>(apiFetch, `/projects/${projectId}/embedding-rebuild`, { signal });
}
/** System Management view: every project and the rebuild that is running (REEMB511-011). */
export async function getEmbeddingChangeOverview(apiFetch: ApiFetch, signal?: AbortSignal) {
  return apiJson<EmbeddingChangeOverview>(apiFetch, "/system/embedding-changes", { signal });
}
export async function getEmbeddingChangeImpact(apiFetch: ApiFetch, payload: EmbeddingChangeRequest) {
  return apiJson<ProjectModelChangeImpactItem>(apiFetch, "/system/embedding-changes/impact", json(payload));
}
export async function changeProjectEmbedding(apiFetch: ApiFetch, payload: EmbeddingChangeRequest) {
  return apiJson<{ project_id: string; embedding_model_id: string; rebuild: EmbeddingRebuildRun | null }>(apiFetch, "/system/embedding-changes", json(payload));
}

/** The consent sent with an Embedding change: both boxes ticked, the numbers the user saw and their estimate. */
export function rebuildConsent(plan: EmbeddingRebuildPlan): EmbeddingRebuildConsent {
  const shown = plan.estimate
    ? { document_count: plan.estimate.document_count, version_count: plan.estimate.version_count, chunk_count: plan.estimate.chunk_count, estimated_tokens: plan.estimate.estimated_tokens }
    : null;
  return { rebuild: true, estimate_acknowledged: true, shown_estimate: shown, estimate_id: plan.estimate_job?.id ?? null };
}

/** Something stops the change before any consent: documents in review or processing, chunks too long, another rebuild. */
export function rebuildBlocked(plan: EmbeddingRebuildPlan | null | undefined) {
  return Boolean(plan && (plan.documents_in_review.length || plan.documents_processing.length
    || plan.estimate?.incompatible_documents.length || plan.estimate?.incompatible_document_count || plan.other_rebuild_running));
}

/** CHG-610 RBEST610-001: the background estimate is still counting. */
export function estimatePending(plan: EmbeddingRebuildPlan | null | undefined) {
  return Boolean(plan?.required && !plan.estimate && (plan.estimate_job?.status === "queued" || plan.estimate_job?.status === "running"));
}
