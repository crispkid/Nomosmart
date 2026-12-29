"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { listProjectChatConversationPage, type ApiFetch, type ProjectChatConversationPage, type ProjectChatConversationResponse } from "@/lib/api";
import { mergeChatHistory } from "@/lib/chatConversationAccess";
import { ReadResource } from "@/lib/readResource";
import { useReadResource } from "@/lib/useReadResource";

const SEARCH_DELAY_MS = 300;

type Options = {
  apiFetch: ApiFetch; projectId: string; enabled: boolean;
  scopeMode: "published" | "document_staging";
  documentVersionId?: string;
  /** A search failed; the page decides whether its access was revoked. */
  onError?: (error: unknown) => void;
};
type More = { of: unknown; status: "idle" | "loading" | "error" };

/** Conversations whose title or questions contain the text, kept apart from the page's own conversations (CHG-638 HISTQUI638-001). */
export function useChatHistorySearch({ apiFetch, projectId, enabled, scopeMode, documentVersionId, onError }: Options) {
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [more, setMore] = useState<More | null>(null);
  const nextPage = useRef(new ReadResource<ProjectChatConversationPage>());
  useEffect(() => {
    const timer = setTimeout(() => setQuery(text.trim()), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [text]);
  useEffect(() => {
    const reads = nextPage.current;
    return () => reads.invalidate();
  }, []);

  const active = enabled && Boolean(text.trim());
  const readPage = useCallback((signal: AbortSignal, cursor?: string) => listProjectChatConversationPage(apiFetch, projectId,
    { scope_mode: scopeMode, document_version_id: documentVersionId, q: query, cursor, signal }), [apiFetch, documentVersionId, projectId, query, scopeMode]);
  const readFirstPage = useCallback((signal: AbortSignal) => readPage(signal), [readPage]);
  const first = useReadResource(readFirstPage, projectId, active && Boolean(query), {
    onStart: () => nextPage.current.invalidate(),
    onError,
  });
  const { data, reload, update } = first;
  const moreStatus = more?.of === readPage ? more.status : "idle";
  const cursor = data?.next_cursor ?? null;
  const loadMore = useCallback(async () => {
    if (!cursor || moreStatus === "loading") return;
    setMore({ of: readPage, status: "loading" });
    try {
      const read = await nextPage.current.run((signal) => readPage(signal, cursor));
      if (!read.committed) return;
      update((page) => ({ ...read.data, items: mergeChatHistory(page.items, read.data.items) }));
      setMore({ of: readPage, status: "idle" });
    } catch {
      setMore({ of: readPage, status: "error" });
    }
  }, [cursor, moreStatus, readPage, update]);
  const remove = useCallback((id: string) => update((page) => ({ ...page, items: page.items.filter((item) => item.id !== id) })), [update]);
  const clear = useCallback(() => setText(""), []);

  return { text, setText, clear, active, query, status: first.status, items: data?.items ?? NO_ITEMS, hasMore: Boolean(cursor), moreStatus, loadMore, reload, remove };
}

const NO_ITEMS: ProjectChatConversationResponse[] = [];

/** The question that made a conversation match when its title does not show why. */
export function matchingQuestion(title: string, questions: string[], query: string) {
  const wanted = query.toLowerCase();
  if (!wanted || title.toLowerCase().includes(wanted)) return null;
  return questions.find((question) => question.toLowerCase().includes(wanted)) ?? null;
}
