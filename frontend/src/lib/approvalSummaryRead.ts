import { getApprovalSummary, type ApiFetch, type ApprovalSummary } from "@/lib/api";

/**
 * REVIEWSUM538-001: the workspace navigation badge and the page itself (home, review workbench) show the
 * same review summary. Within one page (same session fetch and path) they share one request: a read
 * started while another is in flight, or shortly after it succeeded, reuses that result. A new path or
 * a failed read always starts a new request.
 */
const approvalSummaryReuseMs = 10_000;

type SharedRead = { path: string; promise: Promise<ApprovalSummary>; settledAt: number | null };
const sharedReads = new WeakMap<ApiFetch, SharedRead>();

function currentPath() {
  return typeof window === "undefined" ? "" : window.location.pathname;
}

function abortable<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
  return new Promise<T>((resolve, reject) => {
    const abort = () => reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
    signal.addEventListener("abort", abort, { once: true });
    promise.then(
      (value) => { signal.removeEventListener("abort", abort); resolve(value); },
      (error) => { signal.removeEventListener("abort", abort); reject(error); },
    );
  });
}

export function readApprovalSummary(apiFetch: ApiFetch, signal?: AbortSignal, now = Date.now()): Promise<ApprovalSummary> {
  const path = currentPath();
  const shared = sharedReads.get(apiFetch);
  if (shared && shared.path === path && (shared.settledAt === null || now - shared.settledAt < approvalSummaryReuseMs)) {
    return abortable(shared.promise, signal);
  }
  const entry: SharedRead = { path, promise: getApprovalSummary(apiFetch), settledAt: null };
  sharedReads.set(apiFetch, entry);
  entry.promise.then(
    () => { entry.settledAt = Date.now(); },
    () => { if (sharedReads.get(apiFetch) === entry) sharedReads.delete(apiFetch); },
  );
  return abortable(entry.promise, signal);
}
