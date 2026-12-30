"use client";

import { Search } from "lucide-react";
import { useI18n } from "@/lib/i18nClient";
import type { KnowledgeChunk } from "./knowledgeDetailModel";

type SearchedChunk = Pick<KnowledgeChunk, "index" | "title" | "content" | "displayMarkdown" | "tags">;

/** Chunks with this number, or whose title, text or tags contain the search text (CHG-639 CHUNKQ639-001). */
export function matchingChunks<T extends SearchedChunk>(chunks: T[], query: string): T[] {
  const wanted = query.trim().toLowerCase();
  if (!wanted) return chunks;
  const number = /^#?\d+$/.test(wanted) ? Number(wanted.replace("#", "")) : null;
  return chunks.filter((chunk) => chunk.index === number || [chunk.title, chunk.content, chunk.displayMarkdown, ...chunk.tags].some((text) => text?.toLowerCase().includes(wanted)));
}

export function ChunkSearch({ query, onQuery, found, total }: { query: string; onQuery: (value: string) => void; found: number; total: number }) {
  const { t, format } = useI18n();
  const active = Boolean(query.trim());
  return <div className="chunk-search">
    <label className="settings-search">
      <Search aria-hidden="true" size={16} />
      <input aria-label={t("chunkSearchLabel")} maxLength={200} onChange={(event) => onQuery(event.target.value)} placeholder={t("chunkSearchPlaceholder")} type="search" value={query} />
    </label>
    <small role="status">{active ? found ? format("chunkSearchFound", { found, total }) : format("chunkSearchEmpty", { query: query.trim() }) : ""}</small>
  </div>;
}
