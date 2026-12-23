"use client";

import { FeedbackMessage } from "@/components/FeedbackMessage";
import type { ChatDocumentItem } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";

type ProjectChatDocumentScopeProps = {
  /** The versions the open or draft conversation asks; empty = the whole project. Only older conversations list several. */
  scopeIds: string[];
  /** The document of a one-document scope; null or undefined = not (yet) known as a live document. */
  scopeDocument?: ChatDocumentItem | null;
  readyCount: number;
  sourceLabel: string;
  /** The serving status was read: only then is "no ready document" known. */
  statusRead: boolean;
};

/** What the chat asks: the whole project, or the one document it was opened from (CHG-624 LVLUI624-001). */
export function ProjectChatDocumentScope({ scopeIds, scopeDocument, readyCount, sourceLabel, statusRead }: ProjectChatDocumentScopeProps) {
  const { t, format } = useI18n();
  return (
    <div className="project-document-region">
      <div className="project-chat-scope-head">
        <div><strong>{t("projectChatScopeTitle")}</strong><small>{sourceLabel}</small></div>
      </div>
      <div className="project-scope-summary">
        {scopeIds.length > 1 ? <strong>{format("projectChatScopeDocumentCount", { count: scopeIds.length })}</strong>
          : scopeIds.length ? <strong>{scopeDocument ? [scopeDocument.title, scopeDocument.version_label].filter(Boolean).join(" · ") : t("projectChatUnavailableVersion")}</strong>
          : <><strong>{t("projectChatScopeAll")}</strong><small>{format("projectChatScopeAllHelp", { count: readyCount })}</small></>}
      </div>
      {!scopeIds.length && statusRead && readyCount === 0 ? <FeedbackMessage tone="warning">{t("projectChatNoReadyDocuments")}</FeedbackMessage> : null}
    </div>
  );
}
