import type { ProjectChatCitation } from "@/lib/api";

/** One citation per entry for the submission CSV: document name, document, version, chunk and, when known, page (REVIEW-003). */
export function citationSummary(citations: ProjectChatCitation[], documentTitle: string) {
  return citations.map((citation) => [citation.document_title ?? documentTitle, citation.document_id, citation.document_version_id, citation.chunk_id,
    ...(citation.page ? [`page ${citation.page}`] : [])].join("|")).join("; ");
}
