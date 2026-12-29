"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { getPipelineDetails, getProjectDocumentCounts, listProjectDocumentsPage, readProjectDocuments, type ApiFetch, type DocumentListSort, type DocumentListState, type DocumentSummary } from "@/lib/api";
import { ReadResource } from "@/lib/readResource";
import type { useDocumentList } from "@/lib/useDocumentList";
import { useReadResource } from "@/lib/useReadResource";
import { liveDocumentFromSummary, needsPipelineDetailUpfront, type DocumentItem, type Translate } from "./importDocumentModel";

const PAGE_SIZE = 50;
const SEARCH_DELAY_MS = 300;
/** While documents outside the loaded rows are processed, only the counts can tell when they finish. */
const COUNTS_POLL_MS = 30_000;

type Options = {
  apiFetch: ApiFetch; projectId: string; enabled: boolean;
  /** Wording used when a read finishes, so a language switch does not read the documents again. */
  wording: () => Translate;
  list: ReturnType<typeof useDocumentList>;
};
type Page = { documents: DocumentItem[]; cursor: string | null };
type Rest = { of: unknown; cursor: string | null; status: "idle" | "loading" | "error" };

/** The project's documents page by page, with name search, state filter, order and counts (CHG-629 IMPORTUI629-001/002). */
export function useDocumentPages({ apiFetch, projectId, enabled, wording, list }: Options) {
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [state, setState] = useState<DocumentListState | "">("");
  const [sort, setSort] = useState<DocumentListSort>("updated_at");
  const [opened, setOpened] = useState(false);
  const [rest, setRest] = useState<Rest | null>(null);
  const nextPage = useRef(new ReadResource<Page>());
  const { allDocuments, createdImports, replaceLiveDocuments, receiveLiveDocuments } = list;

  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [search]);
  useEffect(() => {
    const reads = nextPage.current;
    return () => reads.invalidate();
  }, []);

  // IMPORTPERF538-001 (F3): only running or failed runs are read with the list, in one request (CHG-635
  // PIPEBATCH635-002); the step list of any other run loads when the user opens it.
  const hydrate = useCallback(async (summaries: DocumentSummary[], signal?: AbortSignal) => {
    const upfront = summaries.flatMap((summary) => summary.latest_version && summary.latest_pipeline?.id && needsPipelineDetailUpfront(summary)
      ? [summary.latest_pipeline.id] : []);
    const details = upfront.length ? await getPipelineDetails(apiFetch, projectId, upfront, signal).catch(() => []) : [];
    const byRun = new Map(details.map((detail) => [detail.id ?? "", detail]));
    return summaries.map((summary) => {
      const detail = byRun.get(summary.latest_pipeline?.id ?? "");
      return liveDocumentFromSummary(summary, wording(), detail?.document_version_id === summary.latest_version?.id ? detail : undefined);
    });
  }, [apiFetch, projectId, wording]);

  const readPage = useCallback(async (cursor: string | null, signal?: AbortSignal): Promise<Page> => {
    const page = await listProjectDocumentsPage(apiFetch, projectId, { q: query, state, sort, cursor, limit: PAGE_SIZE }, signal);
    return { documents: await hydrate(page.items, signal), cursor: page.next_cursor };
  }, [apiFetch, hydrate, projectId, query, sort, state]);
  const readFirstPage = useCallback((signal: AbortSignal) => readPage(null, signal), [readPage]);
  const filtered = Boolean(query || state);
  const first = useReadResource(readFirstPage, projectId, enabled, {
    onStart: () => nextPage.current.invalidate(),
    onData: ({ documents, cursor }) => {
      replaceLiveDocuments(documents, filtered);
      setRest({ of: readPage, cursor, status: "idle" });
      setOpened(true);
    },
  });
  // A page belongs to the search it was read for; rows of an earlier search have no next page.
  const more = first.status === "ready" && rest?.of === readPage ? rest : null;
  const { reload } = first;
  const loadMore = useCallback(async () => {
    if (!more?.cursor || more.status === "loading") return;
    const { cursor } = more;
    setRest({ of: readPage, cursor, status: "loading" });
    try {
      const read = await nextPage.current.run((signal) => readPage(cursor, signal));
      if (!read.committed) return;
      receiveLiveDocuments(read.data.documents, "end");
      setRest({ of: readPage, cursor: read.data.cursor, status: "idle" });
    } catch (error) {
      if ((error as { code?: string }).code === "cursor_invalid") void reload();
      else setRest({ of: readPage, cursor, status: "error" });
    }
  }, [more, readPage, receiveLiveDocuments, reload]);

  const readCounts = useCallback((signal: AbortSignal) => getProjectDocumentCounts(apiFetch, projectId, signal), [apiFetch, projectId]);
  const counts = useReadResource(readCounts, projectId, enabled, {
    keepData: true,
    poll: (result) => "data" in result && result.data.processing > 0 ? COUNTS_POLL_MS : null,
  });
  const { reload: refreshCounts } = counts;
  // The counts are read again when a document on this page changed state or was added here.
  const known = useRef<Map<string, string> | null>(null);
  useEffect(() => {
    const before = known.current;
    const added = new Set(createdImports.map((item) => item.id));
    known.current = new Map(allDocuments.map((item) => [item.id, [item.documentStatus, item.versionStatus, item.pipeline.id, item.pipeline.status].join("|")]));
    if (!before) return;
    if ([...known.current].some(([id, status]) => before.has(id) ? before.get(id) !== status : added.has(id))) void refreshCounts();
  }, [allDocuments, createdImports, refreshCounts]);

  /** Reads the named documents again and shows them, without touching the other rows. */
  const refreshDocuments = useCallback(async (ids: string[], current: () => boolean = () => true) => {
    const documents = await hydrate(await readProjectDocuments(apiFetch, projectId, ids));
    if (current()) receiveLiveDocuments(documents, "start");
    void refreshCounts();
    return documents;
  }, [apiFetch, hydrate, projectId, receiveLiveDocuments, refreshCounts]);
  /** Shows the newest matching documents, for an upload whose outcome never arrived. */
  const refreshNewest = useCallback(async (current: () => boolean) => {
    const page = await listProjectDocumentsPage(apiFetch, projectId, { q: query, state, limit: PAGE_SIZE });
    const documents = await hydrate(page.items);
    if (current()) receiveLiveDocuments(documents, "start");
    void refreshCounts();
  }, [apiFetch, hydrate, projectId, query, receiveLiveDocuments, refreshCounts, state]);

  return {
    search, setSearch, state, setState, sort, setSort, filtered,
    /** The list was read at least once, so the page's actions have what they need. */
    opened, status: first.status, reload,
    hasMore: Boolean(more?.cursor), moreStatus: more?.status ?? "idle", loadMore,
    counts: counts.data, countsStatus: counts.status, refreshCounts, refreshDocuments, refreshNewest,
  };
}
