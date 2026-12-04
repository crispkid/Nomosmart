import { getProjectChatValidationRun, getProjectChatValidationRunItems, getProjectChatValidationRunProgress, type ValidationRunItem, type ValidationRunResponse } from "./api";

type ApiFetch = Parameters<typeof getProjectChatValidationRun>[0];

const RUNNING_STATUSES = ["queued", "running"];
export const VALIDATION_ITEM_IDS_PER_REQUEST = 50;

/** CHG-518 API518-001: ids of the items whose status differs from the last read (or that are new). */
export function changedValidationItemIds(previous: ValidationRunResponse, progress: ValidationRunResponse): string[] {
  const known = new Map(previous.items.map((item) => [item.id, item.status]));
  return (progress.item_states ?? []).filter((state) => known.get(state.id) !== state.status).map((state) => state.id);
}

/**
 * CHG-518 API518-001: the run as a full read would return it, built from the progress view, the
 * re-read changed items and the unchanged items of the last read; null when a changed item is missing.
 */
export function mergeValidationRunProgress(previous: ValidationRunResponse, progress: ValidationRunResponse, changedItems: ValidationRunItem[]): ValidationRunResponse | null {
  const changed = new Set(changedValidationItemIds(previous, progress));
  const fetched = new Map(changedItems.map((item) => [item.id, item]));
  const known = new Map(previous.items.map((item) => [item.id, item]));
  const items: ValidationRunItem[] = [];
  for (const state of progress.item_states ?? []) {
    const item = changed.has(state.id) ? fetched.get(state.id) : known.get(state.id);
    if (!item) return null;
    items.push(item);
  }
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
  return mergeValidationRunProgress(previous, progress, changedItems) ?? getProjectChatValidationRun(apiFetch, projectId, runId, signal);
}
