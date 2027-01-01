
export type GraphContentType = "text" | "image" | "table" | "chart";

export const CHUNK_GRAPH_PREVIEW_LENGTH = 24;

function graphemeSegments(value: string) {
  const segmenter = new Intl.Segmenter(undefined, { granularity: "grapheme" });
  return Array.from(segmenter.segment(value), ({ segment }) => segment);
}

export function chunkContentPreview(content: string | null | undefined) {
  const normalized = typeof content === "string" ? content.trim().replace(/\s+/gu, " ") : "";
  if (!normalized) return null;

  const graphemes = graphemeSegments(normalized);
  const preview = graphemes.slice(0, CHUNK_GRAPH_PREVIEW_LENGTH).join("");
  return graphemes.length > CHUNK_GRAPH_PREVIEW_LENGTH ? `${preview}…` : preview;
}

export function chunkGraphTitle(content: string | null | undefined, fallback: string) {
  return chunkContentPreview(content) ?? fallback;
}

export type DocumentGraphTag = {
  id: string;
  text: string;
  source?: string | null;
};

export type DocumentGraphChunk = {
  chunkIndex: number;
  content: string;
  displayMarkdown?: string | null;
  id: string;
  markdownContent?: string | null;
  type: GraphContentType;
  sourceLabel: string;
  tags: string[];
  tagDetails?: DocumentGraphTag[];
};

// Tags merge into one node by id when present, else by case-insensitive trimmed text,
// so a chunk tag and a document tag with the same identity share a node.
export function graphTagKey(tag: DocumentGraphTag | string) {
  if (typeof tag !== "string" && tag.id.trim()) return `id:${tag.id.trim()}`;
  const text = typeof tag === "string" ? tag : tag.text;
  return `text:${text.trim().toLowerCase()}`;
}

// Prefers tag details (with ids and source); plain tag strings are the fallback.
export function graphChunkTags(chunk: Pick<DocumentGraphChunk, "tags" | "tagDetails">): DocumentGraphTag[] {
  if (chunk.tagDetails?.length) return chunk.tagDetails.filter((tag) => tag.text.trim());
  return chunk.tags.filter((tag) => tag.trim()).map((tag) => ({ id: "", text: tag }));
}

/** The number of tag nodes the preview draws: a tag on several chunks, or on a chunk and the document, counts once. */
export function graphTagCount(chunks: Pick<DocumentGraphChunk, "tags" | "tagDetails">[], documentTags: DocumentGraphTag[]) {
  return new Set([...chunks.flatMap(graphChunkTags), ...documentTags.filter((tag) => tag.text.trim())].map(graphTagKey)).size;
}
