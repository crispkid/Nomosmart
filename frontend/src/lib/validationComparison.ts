import type { createProjectChatValidationRun, ValidationRunItem, ValidationRunResponse } from "@/lib/api";
import { formatDateTime } from "@/lib/dateFormat";

export type ValidationChange = "better" | "worse" | "same" | "unknown";
export type ComparedItem = { item: ValidationRunItem; before: ValidationRunItem | null; change: ValidationChange };
type RerunPayload = Parameters<typeof createProjectChatValidationRun>[2];

const FINISHED = ["completed", "partial_failed", "failed", "cancelled"];

/** RAG-019: questions of a finished batch that failed and may still be asked again. */
export function retryableCount(run: ValidationRunResponse): number {
  return validationRunFinished(run) && run.status !== "cancelled"
    ? run.items.filter((item) => ["failed", "error", "blocked"].includes(item.status) && item.attempt < run.max_attempts).length : 0;
}

export function validationRunFinished(run: Pick<ValidationRunResponse, "status">): boolean {
  return FINISHED.includes(run.status);
}

/** 2 passed, 1 an answer to review, 0 failed or no answer; null when the item says nothing about the answer. */
export function resultLevel(item: ValidationRunItem): number | null {
  if (item.status === "passed") return 2;
  if (item.status === "failed") return 0;
  if (item.status === "needs_review" || item.status === "completed") return item.no_answer ? 0 : 1;
  return null;
}

function questionKey(item: ValidationRunItem): string {
  return JSON.stringify([item.question.trim(), item.conversation_key ?? null, item.turn ?? null]);
}

/** Each item with the same question of the earlier run: first by input id (a rerun keeps it), then by text in order. */
export function compareRuns(items: ValidationRunItem[], earlier: ValidationRunItem[]): ComparedItem[] {
  const byInput = new Map(earlier.map((item) => [item.input_item_id, item]));
  const matched = new Set(items.map((item) => item.input_item_id).filter((id) => byInput.has(id)));
  const byQuestion = new Map<string, ValidationRunItem[]>();
  for (const item of earlier) {
    if (matched.has(item.input_item_id)) continue;
    const key = questionKey(item);
    byQuestion.set(key, [...(byQuestion.get(key) ?? []), item]);
  }
  return items.map((item) => {
    const before = byInput.get(item.input_item_id) ?? byQuestion.get(questionKey(item))?.shift() ?? null;
    const now = resultLevel(item);
    const then = before ? resultLevel(before) : null;
    return { item, before, change: now === null || then === null ? "unknown" : now > then ? "better" : now < then ? "worse" : "same" };
  });
}

/** The batch a rerun came from, else the nearest earlier finished run of the same file and size; null when none is listed. */
export function defaultBaseline(run: ValidationRunResponse, runs: ValidationRunResponse[]): string | null {
  if (run.rerun_of_run_id) return run.rerun_of_run_id;
  const earlier = runs.filter((other) => other.id !== run.id && validationRunFinished(other) && other.created_at < run.created_at
    && other.uploaded_file_name === run.uploaded_file_name && other.total_count === run.total_count);
  return earlier.sort((left, right) => right.created_at.localeCompare(left.created_at))[0]?.id ?? null;
}

/** Menu labels of runs listed newest first; runs of the same file and second are numbered, the earliest first. */
export function runLabels(runs: ValidationRunResponse[], locale: "en" | "zh", unnamed: string): Map<string, string> {
  const used = new Map<string, number>();
  return new Map([...runs].reverse().map((run) => {
    const label = `${formatDateTime(run.created_at, locale)} · ${run.uploaded_file_name ?? unnamed}`;
    const count = (used.get(label) ?? 0) + 1;
    used.set(label, count);
    return [run.id, count > 1 ? `${label} (${count})` : label];
  }));
}

/** An older project run that named several documents; its rerun asks the whole project. */
export function namesSeveralDocuments(run: ValidationRunResponse): boolean {
  return run.run_scope !== "document_staging" && run.selected_document_ids.length > 1;
}

/** The same questions in the same order, asked with today's documents and retrieval settings (VALRERUN639-001). */
export function rerunPayload(run: ValidationRunResponse): RerunPayload {
  const scope = namesSeveralDocuments(run) || !run.selected_document_ids.length ? null : run.selected_document_ids;
  return {
    uploaded_file_name: run.uploaded_file_name,
    // The server accepts an original of the same scope only; several documents become the whole project.
    rerun_of_run_id: namesSeveralDocuments(run) ? null : run.id,
    scope_mode: run.run_scope === "document_staging" ? "document_staging" : "published",
    selected_document_version_ids: scope,
    questions: run.items.map((item) => ({
      input_item_id: item.input_item_id, question: item.question, expected_answer: item.expected_answer, expected_keywords: item.expected_keywords ?? [],
      category: item.category, priority: item.priority, conversation_key: item.conversation_key ?? null, turn: item.conversation_key ? item.turn ?? null : null,
    })),
  };
}
