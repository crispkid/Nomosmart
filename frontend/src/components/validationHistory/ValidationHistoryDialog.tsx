"use client";

import { useCallback, useState } from "react";
import { X } from "lucide-react";
import { StatusToneBadge } from "@/components/AppShell";
import { DataTable } from "@/components/DataTable";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { Modal } from "@/components/Modal";
import { listProjectChatValidationRuns, type ApiFetch, type ValidationRunResponse } from "@/lib/api";
import { formatDateMinute } from "@/lib/dateFormat";
import { useI18n } from "@/lib/i18nClient";
import { useReadResource } from "@/lib/useReadResource";
import { defaultBaseline } from "@/lib/validationComparison";
import { ValidationRunDetail, ValidationRunScope } from "./ValidationRunDetail";

type Props = {
  apiFetch: ApiFetch; projectId: string;
  /** A document version still in progress; without it the project's published documents. */
  documentVersionId?: string;
  /** Whether questions can be asked here now; without it the past results can only be read. */
  canRun: boolean;
  onClose: () => void;
  /** The page clears itself and returns true when the error means its access was revoked. */
  onError: (error: unknown) => boolean;
};

const counted = (run: ValidationRunResponse, ...statuses: string[]) => statuses.reduce((sum, status) => sum + (run.status_counts?.[status] ?? 0), 0);

/** The person's past batch validations: list, results, rerun and comparison (CHG-639 VALHISTUI639-001). */
export function ValidationHistoryDialog({ apiFetch, projectId, documentVersionId, canRun, onClose, onError }: Props) {
  const { t, locale } = useI18n();
  const [open, setOpen] = useState<{ run: ValidationRunResponse; baselineId: string | null } | null>(null);
  const [more, setMore] = useState<"idle" | "loading" | "error">("idle");
  const readPage = useCallback((signal?: AbortSignal, cursor?: string) => listProjectChatValidationRuns(apiFetch, projectId,
    { scope_mode: documentVersionId ? "document_staging" : "published", document_version_id: documentVersionId, cursor, signal }), [apiFetch, documentVersionId, projectId]);
  const readFirst = useCallback((signal: AbortSignal) => readPage(signal), [readPage]);
  const { data, status, reload, update } = useReadResource(readFirst, JSON.stringify([projectId, documentVersionId ?? null]), true,
    { keepData: true, onError: (error) => { onError(error); } });
  const runs = data?.items ?? [];

  async function loadMore() {
    if (!data?.next_cursor || more === "loading") return;
    setMore("loading");
    try {
      const next = await readPage(undefined, data.next_cursor);
      update((page) => ({ ...next, items: [...page.items, ...next.items.filter((run) => !page.items.some((known) => known.id === run.id))] }));
      setMore("idle");
    } catch (error) {
      if (!onError(error)) setMore("error");
    }
  }

  return <Modal aria-labelledby="validation-history-title" className="modal-panel validation-history-modal" onEscape={onClose}>
    <div className="modal-header">
      <div><p className="eyebrow">{t("batchValidation")}</p><h2 id="validation-history-title">{t("validationHistory")}</h2></div>
      <button aria-label={t("close")} className="icon-button" onClick={onClose} type="button"><X size={18} /></button>
    </div>
    {open ? <ValidationRunDetail apiFetch={apiFetch} baselineId={open.baselineId} canRun={canRun} key={open.run.id} onBack={() => { setOpen(null); void reload(); }}
      onBaseline={(baselineId) => setOpen({ run: open.run, baselineId })} onError={onError}
      onRerun={(created, of) => { update((page) => ({ ...page, items: [created, ...page.items] })); setOpen({ run: created, baselineId: of.id }); }}
      projectId={projectId} run={open.run} runs={runs} /> : <div className="validation-history-body">
      <p className="feature-summary">{t("validationHistoryHelp")}</p>
      {status === "loading" && !data ? <p role="status">{t("loadingData")}</p> : null}
      {status === "error" ? <FeedbackMessage tone="error">{t("validationHistoryLoadFailed")} <button className="text-link" onClick={() => void reload()} type="button">{t("retry")}</button></FeedbackMessage> : null}
      {data && !runs.length ? <div className="empty-state"><strong>{t("validationHistoryEmpty")}</strong><span>{t("validationHistoryEmptyHelp")}</span></div> : null}
      {runs.length ? <DataTable columns={[
        { key: "file", header: t("validationHistoryFile"), rowHeader: true, cell: (run) => <><button className="text-link" onClick={() => setOpen({ run, baselineId: defaultBaseline(run, runs) })} type="button">{run.uploaded_file_name ?? t("validationHistoryUnnamed")}</button><small><ValidationRunScope run={run} /></small></> },
        { key: "time", header: t("validationHistoryTime"), cell: (run) => formatDateMinute(run.created_at, locale) },
        { key: "status", header: t("validationHistoryStatus"), cell: (run) => <StatusToneBadge status={run.status} /> },
        { key: "total", header: t("validationHistoryTotal"), cell: (run) => run.total_count },
        { key: "passed", header: t("validationResultPassed"), cell: (run) => counted(run, "passed") },
        { key: "failed", header: t("validationResultFailed"), cell: (run) => counted(run, "failed", "error", "blocked") },
        { key: "review", header: t("validationResultReview"), cell: (run) => counted(run, "needs_review", "completed") },
      ]} rowKey={(run) => run.id} rows={runs} /> : null}
      {more === "error" ? <p role="alert">{t("validationHistoryLoadFailed")}</p> : null}
      {data?.next_cursor ? <button className="action-button secondary" disabled={more === "loading"} onClick={() => void loadMore()} type="button">{t(more === "error" ? "retry" : "validationHistoryMore")}</button> : null}
    </div>}
  </Modal>;
}
