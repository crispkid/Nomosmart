import { csvDocument } from "./csvExport.ts";
import { formatDateTime } from "./dateFormat.ts";
import type { TranslationKey } from "./i18n.ts";

type ApprovalDecision = "approve" | "reject";

type ApprovalConversation = {
  id: string;
  title: string;
  turns: Array<{
    question: string;
    answer: string;
    time: string;
    /** Date and time of the answer; the time column of the export uses it when present (CHG-538 UIFIX538-007). */
    dateTime?: string;
    citation: string;
    evaluation: string;
    suggestion: string;
  }>;
};

export function buildApprovalConversationCsv(conversations: ApprovalConversation[]) {
  const headers = ["conversation_id", "conversation_title", "question", "answer", "time", "citation", "evaluation", "suggested_correction"];
  const rows = conversations.flatMap((conversation) => conversation.turns.map((turn) => [
    conversation.id,
    conversation.title,
    turn.question,
    turn.answer,
    turn.dateTime || turn.time,
    turn.citation,
    turn.evaluation,
    turn.suggestion
  ]));

  return csvDocument(headers, rows);
}

export function canSubmitApprovalDecision(decision: ApprovalDecision, comment: string) {
  return decision === "approve" || comment.trim().length > 0;
}

type ApprovalEvaluation = "correct" | "needs_revision" | "not_evaluated";
type ApprovalChatRecord<C> = {
  conversation_id: string; question: string; answer: string | null; asked_at: string; answered_at: string | null;
  reference_docs: C[]; evaluation: string; revision_suggestion: string | null;
};

/**
 * The chat evidence of an approval grouped into conversations for the detail page and its CSV export. CHG-538
 * UIFIX538-007: the export carries the reviewer's revision suggestion, a localized citation column and the date with
 * the time.
 */
export function approvalConversationsFromRecords<C>(records: ApprovalChatRecord<C>[], options: {
  locale: "en" | "zh"; document: string | null; version: string | null;
  t: (key: TranslationKey) => string; format: (key: TranslationKey, params: Record<string, string | number>) => string;
}) {
  const { locale, document, version, t, format } = options;
  type Conversation = { id: string; title: string; updatedAt: string; turns: Array<{ question: string; answer: string; time: string; dateTime: string;
    citation: string; citations: C[]; evaluation: ApprovalEvaluation; suggestion: string }> };
  const grouped = new Map<string, Conversation>();
  for (const record of records) {
    const at = record.answered_at || record.asked_at;
    const group = grouped.get(record.conversation_id) ?? {
      id: record.conversation_id,
      title: record.question.length > 24 ? `${record.question.slice(0, 24)}...` : record.question,
      updatedAt: formatDateTime(at, locale),
      turns: []
    };
    group.turns.push({
      question: record.question,
      answer: record.answer || t("approvalNoAnswerGenerated"),
      time: new Date(at).toLocaleTimeString(locale === "en" ? "en-US" : "zh-TW", { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
      dateTime: formatDateTime(at, locale),
      citation: record.reference_docs.length ? format("approvalCsvCitationCount", { count: record.reference_docs.length }) : `${document ?? t("approvalDocument")} · ${version ?? ""}`,
      citations: record.reference_docs,
      evaluation: (["correct", "needs_revision", "not_evaluated"].includes(record.evaluation) ? record.evaluation : "not_evaluated") as ApprovalEvaluation,
      suggestion: record.revision_suggestion ?? ""
    });
    grouped.set(record.conversation_id, group);
  }
  return [...grouped.values()];
}
