"use client";

import { Search } from "lucide-react";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { useI18n } from "@/lib/i18nClient";
import type { useChatHistorySearch } from "@/lib/useChatHistorySearch";

type SearchState = ReturnType<typeof useChatHistorySearch>;

export function ChatHistorySearchField({ search }: { search: SearchState }) {
  const { t } = useI18n();
  return <label className="settings-search chat-history-search">
    <Search aria-hidden="true" size={16} />
    <input aria-label={t("chatHistorySearchLabel")} maxLength={200} onChange={(event) => search.setText(event.target.value)} placeholder={t("chatHistorySearchPlaceholder")} type="search" value={search.text} />
  </label>;
}

/** Loading, no match and failure of a running search. */
export function ChatHistorySearchState({ search, shown }: { search: SearchState; shown: number }) {
  const { t, format } = useI18n();
  if (!search.active) return null;
  if (search.status === "loading") return <div className="project-history-state" role="status"><Search aria-hidden="true" size={16} /><span>{t("chatHistorySearching")}</span></div>;
  if (search.status === "error") return <FeedbackMessage tone="error">{t("chatHistorySearchFailed")} <button className="text-link" onClick={() => void search.reload()} type="button">{t("retry")}</button></FeedbackMessage>;
  return shown || search.hasMore ? null : <div className="project-history-state" role="status"><Search aria-hidden="true" size={16} /><span>{format("chatHistorySearchEmpty", { query: search.query })}</span></div>;
}

export function ChatHistorySearchMore({ search }: { search: SearchState }) {
  const { t } = useI18n();
  if (!search.active || !search.hasMore) return null;
  return <>
    {search.moreStatus === "error" ? <p role="alert">{t("chatHistorySearchFailed")}</p> : null}
    <button className="action-button secondary" disabled={search.moreStatus === "loading"} onClick={() => void search.loadMore()} type="button">{t(search.moreStatus === "error" ? "retry" : "chatHistoryLoadMore")}</button>
  </>;
}
