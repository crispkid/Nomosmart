import { apiJson, type ApiFetch } from "@/lib/apiClient/core";

/** One row of `GET /documents/{document_id}/versions` (API_COMPATIBILITY: retained route). */
type DocumentVersionListItem = {
  id: string;
  project_id: string;
  document_id: string;
  version_label: string;
  status: string;
  created_at: string;
};

/**
 * FEREQ538-001 (O9): the version the knowledge page works on — the newest one that is not a cancelled
 * content update (the Backend marks those `review_cancelled`) — chosen from the version list instead of
 * reading the whole knowledge detail. Null when the list has no such version.
 */
export function currentWorkingVersion(versions: readonly DocumentVersionListItem[], projectId: string, documentId: string): DocumentVersionListItem | null {
  let newest: DocumentVersionListItem | null = null;
  for (const version of versions) {
    if (version.project_id !== projectId || version.document_id !== documentId || version.status === "review_cancelled") continue;
    if (!newest || Date.parse(version.created_at) > Date.parse(newest.created_at)) newest = version;
  }
  return newest;
}

export async function listDocumentVersions(apiFetch: ApiFetch, documentId: string, signal?: AbortSignal) {
  return apiJson<DocumentVersionListItem[]>(apiFetch, `/documents/${documentId}/versions?limit=200`, { signal });
}
