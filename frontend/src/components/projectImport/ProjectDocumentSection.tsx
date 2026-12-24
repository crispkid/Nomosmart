"use client";

import type { ReactNode } from "react";
import { AlertTriangle, Clock3, FilePlus2, Search } from "lucide-react";

import { DropdownSelect } from "@/components/DropdownSelect";
import type { DocumentListSort, DocumentListState } from "@/lib/api";
import { formatCount } from "@/lib/numberFormat";
import type { ImportPageDeps } from "./pageDeps";
import type { useDocumentPages } from "./useDocumentPages";

type Props = Pick<ImportPageDeps, "format" | "locale" | "t"> & {
  pages: ReturnType<typeof useDocumentPages>;
  /** How many cards `children` holds. */
  shown: number;
  children: ReactNode;
};

/** The document list with its search, filter, order, messages and "load more" (CHG-629 IMPORTUI629-001). */
export function ProjectDocumentSection({ pages, shown, children, format, locale, t }: Props) {
  const total = pages.counts ? formatCount(pages.counts.total, locale) : null;
  return (
    <section aria-labelledby="project-document-list-title" className="project-document-section">
      <div className="project-document-header">
        <h2 id="project-document-list-title">{t("projectImportDocumentList")}{total !== null ? <span>{format("projectDocumentCount", { count: total })}</span> : null}</h2>
        <div className="document-toolbar">
          <label className="document-search">
            <span className="sr-only">{t("projectImportSearchLabel")}</span>
            <Search aria-hidden="true" size={16} />
            <input
              aria-label={t("projectImportSearchLabel")}
              maxLength={200}
              onChange={(event) => pages.setSearch(event.target.value)}
              placeholder={t("projectImportSearchPlaceholder")}
              type="search"
              value={pages.search}
            />
          </label>
          <label className="document-sort">
            <span className="sr-only">{t("projectImportStateFilter")}</span>
            <DropdownSelect aria-label={t("projectImportStateFilter")} onChange={(event) => pages.setState(event.target.value as DocumentListState | "")} value={pages.state}>
              <option value="">{t("projectImportStateAll")}</option>
              <option value="processing">{t("projectImportPipelineRunning")}</option>
              <option value="failed">{t("statusFailed")}</option>
              <option value="ready_for_extraction">{t("projectImportReadyForExtraction")}</option>
              <option value="inactive">{t("projectImportStatusInactive")}</option>
            </DropdownSelect>
          </label>
          <label className="document-sort">
            <span className="sr-only">{t("sort")}</span>
            <DropdownSelect aria-label={t("sort")} onChange={(event) => pages.setSort(event.target.value as DocumentListSort)} value={pages.sort}>
              <option value="updated_at">{t("projectImportSortUpdatedAt")}</option>
              <option value="title">{t("projectImportSortName")}</option>
            </DropdownSelect>
          </label>
        </div>
      </div>
      {pages.status === "loading" ? <div className="empty-state compact" role="status"><Clock3 size={24} /><p>{t("projectImportLoadingDocuments")}</p></div> : null}
      {pages.status === "error" ? <div className="empty-state compact" role="alert"><AlertTriangle size={24} /><p>{t("projectImportLoadDocumentsFailed")}</p>
        <button className="action-button secondary" onClick={() => { void pages.reload(); }} type="button">{t("retry")}</button></div> : null}
      {pages.status === "ready" && shown === 0 ? (pages.filtered
        ? <div className="empty-state" role="status">{t("projectImportNoMatchingDocuments")}</div>
        : <div className="empty-state compact"><FilePlus2 size={24} /><p>{t("projectImportNoFormalDocuments")}</p></div>) : null}
      <div aria-busy={pages.status === "loading"} className="document-pipeline-list">{children}</div>
      {pages.hasMore ? <div className="document-list-footer">
        {pages.moreStatus === "error" ? <p role="alert">{t("projectImportLoadMoreFailed")}</p> : null}
        <button className="action-button secondary" disabled={pages.moreStatus === "loading"} onClick={() => { void pages.loadMore(); }} type="button">
          {t(pages.moreStatus === "loading" ? "loadingData" : pages.moreStatus === "error" ? "retry" : "uiLoadMore")}
        </button>
      </div> : null}
    </section>
  );
}
