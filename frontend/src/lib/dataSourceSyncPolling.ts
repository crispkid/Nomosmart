/**
 * CHG-538 UIFIX538-002: a manual data source sync is followed until its run finishes or the version window closes.
 * There is no attempt limit (a large source can take minutes); the wait grows from 0.5 s to 2 s and then 5 s.
 */
const FINISHED_SYNC_STATUSES = new Set(["success", "unchanged", "failed"]);

export function isSyncRunFinished(status: string): boolean {
  return FINISHED_SYNC_STATUSES.has(status);
}

export function syncPollDelay(attempt: number): number {
  if (attempt <= 0) return 500;
  return attempt < 30 ? 2000 : 5000;
}

/** Waits before the next read; resolves false at once when the window closed (the signal aborted). */
export function waitForNextSyncPoll(attempt: number, signal?: AbortSignal): Promise<boolean> {
  return new Promise((resolve) => {
    if (signal?.aborted) { resolve(false); return; }
    const stop = () => { window.clearTimeout(timer); resolve(false); };
    const timer = window.setTimeout(() => { signal?.removeEventListener("abort", stop); resolve(true); }, syncPollDelay(attempt));
    signal?.addEventListener("abort", stop, { once: true });
  });
}
