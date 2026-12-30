/**
 * A question carried from another page to a project's question box (CHG-639 REASK639-001). It lives in this page's memory
 * only, never in the URL or browser storage, so question text does not end up in logs or history.
 */
let draft: { projectId: string; question: string } | null = null;

export function setAskDraft(projectId: string, question: string): void {
  draft = { projectId, question };
}

export function askDraftFor(projectId: string | null): string {
  return draft && draft.projectId === projectId ? draft.question : "";
}

export function clearAskDraft(): void {
  draft = null;
}
