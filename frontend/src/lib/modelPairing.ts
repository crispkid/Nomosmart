// Chat ↔ Embedding pairing, the same rule the backend enforces with project_model_pair_required
// (CHG-510 PMOD510-002 shares it between the new-project form, the project settings page and the admin batch dialog).
import type { AIModelResponse } from "@/lib/api";

const modelGroupKeys = ["model_group", "modelGroup", "model_family", "modelFamily", "deployment_group", "deploymentGroup", "project_group", "projectGroup"];

export function modelPairKey(model: AIModelResponse) {
  for (const key of modelGroupKeys) {
    const value = model.config[key];
    if (typeof value === "string" && value.trim()) return `group:${value.trim().toLowerCase()}`;
  }
  return `provider:${model.provider.trim().toLowerCase()}`;
}

export function pairedEmbeddingModelIds(model: AIModelResponse) {
  const value = model.config.paired_embedding_model_ids;
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && item.trim().length > 0) : [];
}

export function chatAcceptsEmbedding(chat: AIModelResponse, embedding: AIModelResponse) {
  const explicit = pairedEmbeddingModelIds(chat).map((id) => id.toLowerCase());
  return explicit.length ? explicit.includes(embedding.id.toLowerCase()) : modelPairKey(chat) === modelPairKey(embedding);
}

/** Embedding models the chat model accepts; every embedding model when no chat model is chosen. */
export function compatibleEmbeddingModels(chat: AIModelResponse | null | undefined, embeddings: AIModelResponse[]) {
  return chat ? embeddings.filter((embedding) => chatAcceptsEmbedding(chat, embedding)) : embeddings;
}

export function isUsableModel(model: AIModelResponse) {
  return model.is_active && !model.deleted_at;
}
