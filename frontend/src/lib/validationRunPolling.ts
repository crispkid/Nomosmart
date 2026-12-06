import { getProjectChatValidationRun, getProjectChatValidationRunItems, getProjectChatValidationRunProgress, type ValidationRunItem, type ValidationRunResponse } from "./api";

type ApiFetch = Parameters<typeof getProjectChatValidationRun>[0];

const RUNNING_STATUSES = ["queued", "running"];
export const VALIDATION_ITEM_IDS_PER_REQUEST = 50;
export const VALIDATION_POLL_MS = 2500;
export const VALIDATION_SCOPE_MISMATCH = "validation_scope_mismatch";

/**
 * CHG-520 VAL520-002: a queued or running run is read again every 2.5 s, also after a failed read
 * (a passing network or server error); it stops when the run has finished or no longer matches the page.
 */
export function validationPollDelay(outcome: { data: ValidationRunResponse } | { error: unknown }): number | null {
  if ("data" in outcome) return RUNNING_STATUSES.includes(outcome.data.status) ? VALIDATION_POLL_MS : null;
  return outcome.error instanceof Error && outcome.error.message === VALIDATION_SCOPE_MISMATCH ? null : VALIDATION_POLL_MS;
}

/** CHG-518 API518-001: ids of the items whose status differs from the last read (or that are new). */
export function changedValidationItemIds(previous: ValidationRunResponse, progress: ValidationRunResponse): string[] {
  const known = new Map(previous.items.map((item) => [item.id, item.status]));
  return (progress.item_states ?? []).filter((state) => known.get(state.id) !== state.status).map((state) => state.id);
}

/** CHG-520 VAL520-008: true when the run-level values of the progress view equal the last read. */
function sameRunSummary(previous: ValidationRunResponse, progress: ValidationRunResponse): boolean {
  const before = previous as unknown as Record<string, unknown>;
  const after = progress as unknown as Record<string, unknown>;
  return Object.keys(after).every((key) => key === "items" || key === "item_states" || JSON.stringify(before[key]) === JSON.stringify(after[key]));
}

/**
 * CHG-518 API518-001: the run as a full read would return it, built from the progress view, the
 * re-read changed items and the unchanged items of the last read; null when a changed item is missing.
 * CHG-520 VAL520-008: the caller passes the changed ids it already computed, and a poll that changed
 * nothing returns the last read itself, so the answers are not rendered again.
 */
export function mergeValidationRunProgress(previous: ValidationRunResponse, progress: ValidationRunResponse, changedItems: ValidationRunItem[], changedIds?: string[]): ValidationRunResponse | null {
  const changed = new Set(changedIds ?? changedValidationItemIds(previous, progress));
  const fetched = new Map(changedItems.map((item) => [item.id, item]));
  const known = new Map(previous.items.map((item) => [item.id, item]));
  const items: ValidationRunItem[] = [];
  for (const state of progress.item_states ?? []) {
    const item = changed.has(state.id) ? fetched.get(state.id) : known.get(state.id);
    if (!item) return null;
    items.push(item);
  }
  if (!changed.size && items.length === previous.items.length && items.every((item, index) => item === previous.items[index]) && sameRunSummary(previous, progress)) return previous;
  return { ...progress, items, item_states: undefined };
}

/**
 * CHG-518 API518-001: reads a polled validation run. The first read and the read after the run leaves
 * queued/running are full reads; in between it reads the progress view and fetches only changed items.
 */
export async function readValidationRunUpdate(apiFetch: ApiFetch, projectId: string, runId: string, previous: ValidationRunResponse | null, signal?: AbortSignal): Promise<ValidationRunResponse> {
  if (!previous || previous.id !== runId) return getProjectChatValidationRun(apiFetch, projectId, runId, signal);
  const progress = await getProjectChatValidationRunProgress(apiFetch, projectId, runId, signal);
  if (!RUNNING_STATUSES.includes(progress.status) || !progress.item_states) return getProjectChatValidationRun(apiFetch, projectId, runId, signal);
  const changedIds = changedValidationItemIds(previous, progress);
  const changedItems: ValidationRunItem[] = [];
  for (let index = 0; index < changedIds.length; index += VALIDATION_ITEM_IDS_PER_REQUEST) {
    const page = await getProjectChatValidationRunItems(apiFetch, projectId, runId, changedIds.slice(index, index + VALIDATION_ITEM_IDS_PER_REQUEST), signal);
    changedItems.push(...page.items);
  }
  return mergeValidationRunProgress(previous, progress, changedItems, changedIds) ?? getProjectChatValidationRun(apiFetch, projectId, runId, signal);
}
