import { checkDocumentDuplicates, type ApiFetch, type DocumentDuplicateMatch } from "@/lib/api";

/** CHG-497 DUP497-002: the server checks at most this many content hashes per request. */
const HASHES_PER_REQUEST = 50;

/** Lowercase hex SHA-256 of a file's content, computed in the browser (D497-04). */
export async function contentSha256(file: Blob): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}

/** The match for each file, in file order (null when the project has no same-content version). */
export function matchesForFiles(digests: readonly string[], matches: readonly DocumentDuplicateMatch[]): (DocumentDuplicateMatch | null)[] {
  const bySha = new Map(matches.map(match => [match.sha256, match]));
  return digests.map(digest => bySha.get(digest) ?? null);
}

/** A file is skipped when the project already has its content, unless the user chose to upload it anyway. */
export function skippedAsDuplicate(index: number, matches: readonly (DocumentDuplicateMatch | null)[] | null, uploadAnyway: readonly number[]): boolean {
  return Boolean(matches?.[index]) && !uploadAnyway.includes(index);
}

// UPLOADDUP538-001 (O7): a selected file is read and hashed once; adding files hashes only the new ones.
const fileDigests = new WeakMap<Blob, Promise<string>>();

/** The content hash of a file within the upload size limit (cached per file), or null for a larger file. */
export function uploadFileDigest(file: Blob, maxBytes: number): Promise<string> | null {
  if (file.size > maxBytes) return null;
  let digest = fileDigests.get(file);
  if (!digest) {
    digest = contentSha256(file);
    fileDigests.set(file, digest);
    digest.catch(() => { if (fileDigests.get(file) === digest) fileDigests.delete(file); });
  }
  return digest;
}

/**
 * The match for each file, in file order. Files over `maxBytes` cannot be uploaded, so they are neither
 * read nor checked and their entry is null (UPLOADDUP538-001).
 */
export async function checkUploadDuplicates(apiFetch: ApiFetch, projectId: string, files: readonly File[], maxBytes = Number.POSITIVE_INFINITY): Promise<(DocumentDuplicateMatch | null)[]> {
  const fileDigestsInOrder = await Promise.all(files.map((file) => uploadFileDigest(file, maxBytes)));
  const digests = fileDigestsInOrder.filter((digest): digest is string => digest !== null);
  const unique = Array.from(new Set(digests));
  const matches: DocumentDuplicateMatch[] = [];
  for (let start = 0; start < unique.length; start += HASHES_PER_REQUEST) {
    matches.push(...(await checkDocumentDuplicates(apiFetch, projectId, unique.slice(start, start + HASHES_PER_REQUEST))).matches);
  }
  return matchesForSelection(fileDigestsInOrder, matches);
}

/** The match for each selected file; a file that was not hashed (over the size limit) has none. */
export function matchesForSelection(digests: readonly (string | null)[], matches: readonly DocumentDuplicateMatch[]): (DocumentDuplicateMatch | null)[] {
  const found = matchesForFiles(digests.filter((digest): digest is string => digest !== null), matches);
  let next = 0;
  return digests.map((digest) => digest === null ? null : found[next++]);
}
