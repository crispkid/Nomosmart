"use client";

import type { Dispatch, SetStateAction } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { ProjectServingStatusResponse } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";
import { statusLabel } from "@/components/AppShell";

type ProjectChatServingStatusProps = {
  servingExpanded: boolean;
  servingReadinessLabel: string;
  servingStatus: ProjectServingStatusResponse | null;
  setServingExpanded: Dispatch<SetStateAction<boolean>>;
};

/** Collapsible serving readiness summary for the project chat sidebar (OPT424-038). */
export function ProjectChatServingStatus({ servingExpanded, servingReadinessLabel, servingStatus, setServingExpanded }: ProjectChatServingStatusProps) {
  const { t, format } = useI18n();
  return (
    <section className={`project-serving-status readiness-${servingStatus?.readiness ?? "loading"}`} aria-label={t("projectChatServingStatus")}>
      <button aria-expanded={servingExpanded} className="project-serving-toggle" onClick={() => setServingExpanded((current) => !current)} type="button">
        <span><strong>{servingReadinessLabel}</strong><small>{format("projectChatServingSummary", { active: servingStatus?.active_document_count ?? 0, index: servingStatus?.ready_index_count ?? 0, graph: servingStatus?.graph_ready_count ?? 0 })}</small></span>
        {servingExpanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
      </button>
      {servingExpanded ? (
        <div className="project-serving-documents">
          {(servingStatus?.documents ?? []).slice(0, 3).map((document) => (
            <span key={document.document_version_id}>{document.document_title} · {document.version_label} · {format("projectChatPublicationGeneration", { generation: document.publication_generation })} · {document.index_ready ? t("projectChatIndexReady") : t("projectChatIndexNotReady")} · {document.graph_sync_status ? format("projectChatGraphStatus", { status: statusLabel(document.graph_sync_status, t) }) : t("projectChatGraphUnknown")}</span>
          ))}
          {/* CHG-621 CHATUI621-001: the page reads 3 documents; the rest is counted from the summary. */}
          {servingStatus && servingStatus.active_document_count > Math.min(3, servingStatus.documents.length) ? <span>{format("projectChatServingMore", { count: servingStatus.active_document_count - Math.min(3, servingStatus.documents.length) })}</span> : null}
        </div>
      ) : null}
    </section>
  );
}
