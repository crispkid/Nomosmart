// CHG-510: prompt preview and trial, project prompts and project model-change impact.
import { apiJson, type ApiFetch } from "./core";
import type { SystemPromptResponse } from "./identityTypes";
import type { ProjectChatCitation } from "./servingTypes";

export type PromptModelType = "Chat" | "Tagging" | "Judge";
export type PromptDraftScope = "global" | "model" | "project";

export type PromptPreviewRequest = {
  model_type: PromptModelType;
  model_id?: string | null;
  project_id?: string | null;
  draft_scope?: PromptDraftScope | null;
  draft_content?: string | null;
};

export type PromptTrialRequest = PromptPreviewRequest & {
  question?: string | null;
  text?: string | null;
  answer?: string | null;
  expected_answer?: string | null;
};

export type PromptPreviewLayer = {
  source: "builtin_role" | "global" | "model" | "project" | "locked_rules" | string;
  order: number;
  version_id: string | null;
  content: string;
  content_length: number;
  content_hash: string;
  editable: boolean;
  is_draft: boolean;
};

export type PromptPreviewResponse = {
  model_type: PromptModelType;
  model_id: string | null;
  model_name: string | null;
  project_id: string | null;
  content: string;
  content_length: number;
  content_hash: string;
  layers: PromptPreviewLayer[];
};

export type PromptTrialResponse = {
  model_type: PromptModelType;
  model_id: string;
  model_name: string;
  model_called: boolean;
  answer: string | null;
  citations: ProjectChatCitation[];
  tags: string[];
  score: number | null;
  reason: string | null;
  token_usage: Record<string, unknown> | null;
};

export type ProjectModelChangeImpactItem = {
  project_id: string;
  project_name: string;
  changed: ("chat" | "embedding" | "ocr" | "tagging")[];
  impacts: string[];
  external_services: { field: string; provider: string; endpoint_host: string | null }[];
  chat_embedding_compatible: boolean;
  new_chat_model_has_prompt: boolean;
  processing_document_count: number;
  validation_result_count: number;
  /** CHG-511: present when the Embedding model changes. */
  embedding_rebuild?: import("./embeddingRebuildRequests").EmbeddingRebuildPlan | null;
};

export type ProjectModelSelection = {
  llm_model_id?: string | null;
  embedding_model_id?: string | null;
  ocr_model_id?: string | null;
  tagging_model_id?: string | null;
};

const json = (body: unknown) => ({ method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

export async function previewSystemPrompt(apiFetch: ApiFetch, payload: PromptPreviewRequest) {
  return apiJson<PromptPreviewResponse>(apiFetch, "/system-prompts/preview", json(payload));
}
export async function trialSystemPrompt(apiFetch: ApiFetch, payload: PromptTrialRequest) {
  return apiJson<PromptTrialResponse>(apiFetch, "/system-prompts/trial", json(payload));
}
export async function listProjectPrompts(apiFetch: ApiFetch, projectId: string, signal?: AbortSignal) {
  return apiJson<SystemPromptResponse[]>(apiFetch, `/projects/${projectId}/system-prompts`, { signal });
}
export async function saveProjectPrompt(apiFetch: ApiFetch, projectId: string, modelType: "Chat" | "Tagging", payload: { content: string; is_active: boolean }) {
  return apiJson<SystemPromptResponse>(apiFetch, `/projects/${projectId}/system-prompts/${modelType}`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ ...payload, change_reason: null }) });
}
export async function activateProjectPrompt(apiFetch: ApiFetch, projectId: string, modelType: "Chat" | "Tagging", versionId?: string | null) {
  return apiJson<SystemPromptResponse>(apiFetch, `/projects/${projectId}/system-prompts/${modelType}/activate`, json({ version_id: versionId ?? null }));
}
export async function deactivateProjectPrompt(apiFetch: ApiFetch, projectId: string, modelType: "Chat" | "Tagging") {
  return apiJson<SystemPromptResponse>(apiFetch, `/projects/${projectId}/system-prompts/${modelType}/deactivate`, { method: "POST" });
}
export async function previewProjectPrompt(apiFetch: ApiFetch, projectId: string, payload: PromptPreviewRequest) {
  return apiJson<PromptPreviewResponse>(apiFetch, `/projects/${projectId}/system-prompts/preview`, json(payload));
}
export async function trialProjectPrompt(apiFetch: ApiFetch, projectId: string, payload: PromptTrialRequest) {
  return apiJson<PromptTrialResponse>(apiFetch, `/projects/${projectId}/system-prompts/trial`, json(payload));
}
export async function getProjectModelChangeImpact(apiFetch: ApiFetch, projectIds: string[], selection: ProjectModelSelection) {
  const response = await apiJson<{ items: ProjectModelChangeImpactItem[] }>(apiFetch, "/projects/model-change-impact", json({ project_ids: projectIds, ...selection }));
  return response.items;
}
