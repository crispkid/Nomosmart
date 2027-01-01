// Document chat test model: types and pure helpers (split from the chat-test page, OPT424-038).
import { recordTurnContext } from "@/components/ChatTurnContextNote";
import { type ChatTurnContext, type KnowledgeDetailResponse, type ValidationRunResponse, type ProjectChatCitation } from "@/lib/api";
import { type TranslationKey } from "@/lib/i18nClient";
import { operationalCodeMessage, operationalErrorMessage } from "@/lib/operationalMessages";

export type Judgment = "correct" | "needs_revision";
export type AnswerEvaluation = { judgment: Judgment; suggestion: string };
export type Translate = (key: TranslationKey) => string;
type Format = (key: TranslationKey, params: Record<string, string | number>) => string;
export type ConversationEntry = {
  id: string;
  recordId?: string;
  validationStatus?: string;
  question: string;
  answer?: string;
  askedAt: string;
  answeredAt?: string | null;
  citations: ProjectChatCitation[];
  loading?: boolean;
  error?: string;
  status?: "answered" | "no_answer";
  context?: ChatTurnContext;
};

export function validationEntries(run: ValidationRunResponse, t: Translate, format: Format): ConversationEntry[] {
  const running = ["queued", "running"].includes(run.status);
  return run.items.map((item, index) => ({
    id: item.id,
    recordId: item.chat_record_id ?? undefined,
    validationStatus: item.status,
    question: item.conversation_key ? `${format("validationScenarioTurnLabel", { key: item.conversation_key, turn: item.turn ?? 0 })}｜${item.question}` : item.question,
    answer: item.answer ?? (item.status === "blocked" ? t("validationBlockedPreviousTurn") : item.status === "cancelled" ? t("statusCancelled") : undefined),
    context: recordTurnContext(item),
    askedAt: new Date(Date.parse(run.created_at) + index).toISOString(),
    answeredAt: item.answer ? run.completed_at : null,
    citations: item.citations,
    loading: running && ["pending", "running"].includes(item.status),
    error: item.status === "error" ? operationalCodeMessage(item.error_code, t, format, "documentChatQueryFailed") : undefined,
    status: item.answer ? "answered" : undefined
  }));
}

/** What an empty conversation says: the invitation to ask only when this version can be asked here. */
export function emptyConversationKey(detail: Pick<KnowledgeDetailResponse, "chat_access"> | null, failed: boolean): TranslationKey {
  if (failed) return "documentChatUnavailable";
  if (!detail) return "loadingData";
  if (documentChatReady(detail)) return "emptyConversation";
  return detail.chat_access?.mode === "published" || detail.chat_access?.mode === "history_only" ? "documentChatReadOnly" : "documentChatNotReady";
}

/** This unpublished version is extracted and indexed: it can be asked here and submitted for review. */
export function documentChatReady(detail: Pick<KnowledgeDetailResponse, "chat_access"> | null): boolean {
  return detail?.chat_access?.mode === "staging" && detail.chat_access.query_enabled;
}

export function retrievalErrorMessage(error: unknown, t: Translate, format: Format) {
  const code = typeof error === "object" && error !== null && "code" in error ? String((error as { code?: unknown }).code) : "";
  if (code === "embedding_provider_required" || code === "embedding_model_required" || code === "embedding_adapter_credential_required" || code === "embedding_adapter_secret_ref_unresolved") return t("projectChatEmbeddingProviderRequired");
  if (code === "query_embedding_failed" || code === "embedding_adapter_unavailable" || code === "embedding_adapter_provider_rejected" || code === "embedding_response_invalid") return t("projectChatQueryEmbeddingFailed");
  if (code === "vector_index_not_ready" || code === "embedding_profile_required") return t("projectChatVectorIndexNotReady");
  if (code === "embedding_profile_mismatch") return t("projectChatEmbeddingProfileMismatch");
  if (code === "hybrid_retrieval_failed" || code === "opensearch_retrieval_unavailable") return t("projectChatOpenSearchUnavailable");
  if (code === "retrieval_scope_inconsistent") return t("projectChatRetrievalScopeInconsistent");
  if (code === "provider_response_contract_invalid") return t("chatCitationProviderMismatch");
  return operationalErrorMessage(error, t, format, "documentChatQueryFailed");
}
