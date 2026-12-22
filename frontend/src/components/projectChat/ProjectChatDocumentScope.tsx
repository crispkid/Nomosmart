"use client";

import { useEffect, useState } from "react";
import { Check, MessageSquarePlus, Search, X } from "lucide-react";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { listChatDocuments, type ApiFetch, type ChatDocumentItem, type DocumentScope } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { SELECTED_SCOPE_MAX } from "./projectChatModel";

type ProjectChatDocumentScopeProps = {
  apiFetch: ApiFetch;
  projectId: string | null;
  fixedVersionId?: string;
  /** Live documents already read, by version id; null = not a live document of the project. */
  knownDocuments: Record<string, ChatDocumentItem | null>;
  rememberDocuments: (items: ChatDocumentItem[]) => void;
  readyCount: number;
  sourceLabel: string;
  scopeMode: DocumentScope;
  setScopeMode: (mode: DocumentScope) => void;
  selectedIds: string[];
  setSelectedIds: (update: (current: string[]) => string[]) => void;
  draftUsable: boolean;
  scopeDirty: boolean;
  startScopedConversation: () => void;
};

const SEARCH_DELAY_MS = 300;
type ListResult = { key: string; items: ChatDocumentItem[]; cursor: string | null; truncated: boolean; state: "idle" | "loading" | "ready" | "error"; error: string };
const EMPTY_RESULT: ListResult = { key: "", items: [], cursor: null, truncated: false, state: "idle", error: "" };

/** Reference document scope of the project chat: every active document, or up to 200 chosen ones (CHG-621 CHATUI621-002). */
export function ProjectChatDocumentScope({ apiFetch, projectId, fixedVersionId, knownDocuments, rememberDocuments, readyCount, sourceLabel, scopeMode, setScopeMode, selectedIds, setSelectedIds, draftUsable, scopeDirty, startScopedConversation }: ProjectChatDocumentScopeProps) {
  const { t, format } = useI18n();
  const [query, setQuery] = useState("");
  // The list read for one key (mode and search text); a result for another key is not shown, so nothing is reset
  // synchronously when the key changes (CHG-621 CHATDOC621-001).
  const [result, setResult] = useState<ListResult>(EMPTY_RESULT);
  const choosing = fixedVersionId === undefined && scopeMode === "selected" && Boolean(projectId);
  const searchText = query.trim();
  const tooShort = searchText.length === 1;
  const listKey = choosing && !tooShort ? `${projectId}\n${searchText}` : "";
  const current = result.key === listKey ? result : { ...EMPTY_RESULT, key: listKey, state: listKey ? "loading" as const : "idle" as const };
  const { items, cursor, truncated, state: listState, error: listError } = current;

  // Browsing reads the newest page; a name of 2 or more characters searches.
  useEffect(() => {
    if (!listKey) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      listChatDocuments(apiFetch, projectId!, { q: searchText || undefined, signal: controller.signal })
        .then((page) => {
          rememberDocuments(page.items);
          setResult({ key: listKey, items: page.items, cursor: page.next_cursor ?? null, truncated: Boolean(page.truncated), state: "ready", error: "" });
        })
        .catch((error: unknown) => {
          if (controller.signal.aborted) return;
          setResult({ ...EMPTY_RESULT, key: listKey, state: "error", error: operationalErrorMessage(error, t, format, "projectChatDocumentListFailed") });
        });
    }, searchText ? SEARCH_DELAY_MS : 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [apiFetch, format, listKey, projectId, rememberDocuments, searchText, t]);

  async function loadMore() {
    if (!projectId || !cursor || listState === "loading") return;
    const key = listKey;
    setResult({ ...current, state: "loading" });
    try {
      const page = await listChatDocuments(apiFetch, projectId, { cursor });
      rememberDocuments(page.items);
      setResult((latest) => latest.key !== key ? latest : {
        ...latest, state: "ready", cursor: page.next_cursor ?? null,
        items: [...latest.items, ...page.items.filter((item) => !latest.items.some((known) => known.document_version_id === item.document_version_id))],
      });
    } catch (error) {
      setResult((latest) => latest.key !== key ? latest : { ...latest, state: "error", error: operationalErrorMessage(error, t, format, "projectChatDocumentListFailed") });
    }
  }

  function toggle(item: ChatDocumentItem) {
    if (!item.index_ready) return;
    setSelectedIds((current) => current.includes(item.document_version_id)
      ? current.filter((id) => id !== item.document_version_id)
      : current.length >= SELECTED_SCOPE_MAX ? current : [...current, item.document_version_id]);
  }

  const limitReached = selectedIds.length >= SELECTED_SCOPE_MAX;
  const fixedDocument = fixedVersionId !== undefined ? knownDocuments[fixedVersionId] : undefined;
  return (
    <div className="project-document-region">
      <div className="project-chat-scope-head">
        <div><strong>{t("projectChatScopeTitle")}</strong><small>{sourceLabel}</small></div>
      </div>
      {fixedVersionId !== undefined ? (
        <div className="project-scope-selected" aria-label={t("projectChatSelectedDocuments")}>
          <span>{fixedDocument ? `${fixedDocument.title} · ${fixedDocument.version_label ?? ""}` : t("projectChatUnavailableVersion")}</span>
        </div>
      ) : (
        <div className="project-scope-modes" role="radiogroup" aria-label={t("projectChatScopeTitle")}>
          <label className={scopeMode === "all" ? "active" : ""}>
            <input checked={scopeMode === "all"} name="project-chat-scope" onChange={() => setScopeMode("all")} type="radio" />
            <span><strong>{t("projectChatScopeAll")}</strong><small>{format("projectChatScopeAllHelp", { count: readyCount })}</small></span>
          </label>
          <label className={scopeMode === "selected" ? "active" : ""}>
            <input checked={scopeMode === "selected"} name="project-chat-scope" onChange={() => setScopeMode("selected")} type="radio" />
            <span><strong>{t("projectChatScopeSelected")}</strong><small>{format("projectChatScopeSelectedHelp", { count: selectedIds.length, max: SELECTED_SCOPE_MAX })}</small></span>
          </label>
        </div>
      )}
      {choosing ? (
        <>
          {selectedIds.length ? (
            <div className="project-scope-selected" aria-label={t("projectChatSelectedDocuments")}>
              {selectedIds.map((id) => {
                const known = knownDocuments[id];
                const title = known ? known.title : t("projectChatUnavailableVersion");
                return <span className={known && known.index_ready ? "" : "unavailable"} key={id}>{title}<button aria-label={format("projectChatRemoveSelectedDocument", { title })} onClick={() => setSelectedIds((current) => current.filter((value) => value !== id))} type="button"><X size={16} /></button></span>;
              })}
            </div>
          ) : null}
          <label className="project-document-search"><Search size={16} /><input aria-label={t("projectChatSearchReferenceDocuments")} onChange={(event) => setQuery(event.target.value)} placeholder={t("projectChatSearchDocumentPlaceholder")} value={query} /></label>
          {tooShort ? <small className="project-scope-note">{t("projectChatSearchMinLength")}</small> : null}
          {listState === "error" ? <FeedbackMessage tone="warning">{listError}</FeedbackMessage> : null}
          <div className="project-document-options" aria-busy={listState === "loading"}>
            {items.map((item) => {
              const selected = selectedIds.includes(item.document_version_id);
              const disabled = !item.index_ready || (!selected && limitReached);
              return <button aria-disabled={disabled} aria-pressed={selected} className={`${selected ? "selected" : ""}${disabled ? " disabled" : ""}`} disabled={disabled} key={item.document_version_id} onClick={() => toggle(item)} type="button"><span className="document-check">{selected ? <Check size={16} /> : null}</span><span><strong>{item.title}{!item.index_ready ? <em>{t("projectChatDocumentIndexNotReady")}</em> : null}</strong><small>{item.version_label ?? ""}{item.source_type ? ` · ${item.source_type}` : ""} · {format("projectChatChunkCountInline", { count: item.chunk_count })}{!item.index_ready ? ` · ${t("projectChatDocumentUnavailableHelp")}` : ""}</small></span></button>;
            })}
            {listState === "ready" && !items.length ? <small className="project-scope-note">{t("projectChatSearchNoMatch")}</small> : null}
            {truncated ? <small className="project-scope-note">{format("projectChatSearchTruncated", { count: items.length })}</small> : null}
            {cursor && !searchText ? <button className="action-button secondary project-scope-more" disabled={listState === "loading"} onClick={() => void loadMore()} type="button">{t("projectChatLoadMoreDocuments")}</button> : null}
          </div>
          {limitReached ? <FeedbackMessage tone="info">{format("projectChatScopeLimitReached", { max: SELECTED_SCOPE_MAX })}</FeedbackMessage> : null}
        </>
      ) : null}
      {!draftUsable && fixedVersionId === undefined ? <FeedbackMessage tone="warning">{t(scopeMode === "all" ? "projectChatNoReadyDocuments" : "projectChatSelectAtLeastOne")}</FeedbackMessage> : null}
      {scopeDirty && draftUsable ? <button className="action-button scope-apply" onClick={startScopedConversation} type="button"><MessageSquarePlus size={16} /> {t("projectChatNewConversationWithScope")}</button> : null}
    </div>
  );
}
