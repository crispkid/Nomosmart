"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, CircleStop, Download, RotateCcw } from "lucide-react";
import { StatusToneBadge, ToneBadge, type BadgeTone } from "@/components/AppShell";
import { ChatResponseEvidence } from "@/components/ChatResponseEvidence";
import { DropdownSelect } from "@/components/DropdownSelect";
import { FeedbackConfirm } from "@/components/FeedbackConfirm";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { Pagination } from "@/components/Pagination";
import { retrievalErrorMessage } from "@/components/projectChat/projectChatModel";
import { cancelProjectChatValidationRun, createProjectChatValidationRun, downloadProjectChatValidationRunCsv, getProjectChatValidationRun, retryFailedProjectChatValidationItems, type ApiFetch, type ValidationRunItem, type ValidationRunResponse } from "@/lib/api";
import { formatDateTime } from "@/lib/dateFormat";
import { saveBlobAs } from "@/lib/download";
import { useI18n, type TranslationKey } from "@/lib/i18nClient";
import { operationalCodeMessage } from "@/lib/operationalMessages";
import { useReadResource } from "@/lib/useReadResource";
import { compareRuns, namesSeveralDocuments, rerunPayload, retryableCount, runLabels, validationRunFinished, type ComparedItem, type ValidationChange } from "@/lib/validationComparison";
import { readValidationRunUpdate, validationPollDelay } from "@/lib/validationRunPolling";

const ITEMS_PER_PAGE = 50;
const CHANGES: [ValidationChange, TranslationKey, BadgeTone][] = [
  ["better", "validationChangeBetter", "accent"], ["worse", "validationChangeWorse", "danger"],
  ["same", "validationChangeSame", "neutral"], ["unknown", "validationChangeUnknown", "amber"],
];

function result(item: ValidationRunItem): [TranslationKey, BadgeTone] {
  if (item.status === "passed") return ["validationResultPassed", "accent"];
  if (item.status === "failed") return [item.no_answer ? "validationResultNoAnswer" : "validationResultFailed", "danger"];
  if (item.status === "needs_review" || item.status === "completed") return item.no_answer ? ["validationResultNoAnswer", "danger"] : ["validationResultReview", "info"];
  if (item.status === "error") return ["validationResultError", "amber"];
  if (item.status === "blocked") return ["validationResultBlocked", "amber"];
  if (item.status === "cancelled") return ["statusCancelled", "neutral"];
  if (item.status === "skipped") return ["statusSkipped", "neutral"];
  return [item.status === "running" ? "statusRunning" : "validationResultWaiting", "info"];
}

function ResultBadge({ item }: { item: ValidationRunItem }) {
  const { t } = useI18n();
  const [label, tone] = result(item);
  return <ToneBadge tone={tone}>{t(label)}</ToneBadge>;
}

/** Score, time and reason of one answered item; the stored reason starts with codes that say nothing to the reader. */
export function ValidationItemFigures({ item }: { item: ValidationRunItem }) {
  const { t, format } = useI18n();
  const stored = item.evaluation_reason ?? "";
  const reason = stored === "judge_not_configured" ? t("validationJudgeNotConfigured")
    : stored.startsWith("judge_failed:") ? t("validationJudgeFailed") : stored.replace(/^judge_model:[^;]*;\s*/, "");
  const timed = item.latency_ms !== null && item.latency_ms !== undefined;
  const scored = item.score !== null && item.score !== undefined;
  return <>
    {scored || item.answer ? <p><strong>{t("validationItemScoreLabel")}</strong> {scored ? format("validationItemScore", { score: Number(item.score!.toFixed(2)) }) : t("validationItemNotScored")}</p> : null}
    {timed ? <p><strong>{t("validationItemTimeLabel")}</strong> {format("validationItemTime", { value: (item.latency_ms! / 1000).toFixed(1) })}</p> : null}
    {reason ? <p><strong>{t("validationEvaluationReason")}</strong> {reason}</p> : null}
  </>;
}

/** Which documents a batch asks; a batch of a document version in progress only ever asks that version. */
export function ValidationRunScope({ run }: { run: Pick<ValidationRunResponse, "run_scope" | "selected_document_ids"> }) {
  const { t, format } = useI18n();
  if (run.run_scope === "document_staging") return null;
  const count = run.selected_document_ids.length;
  return <span>{t("validationScope")}{t("labelColon")}{count ? format("projectChatScopeDocumentCount", { count }) : t("projectChatScopeAllShort")}</span>;
}

type Props = {
  apiFetch: ApiFetch; projectId: string; run: ValidationRunResponse; runs: ValidationRunResponse[]; canRun: boolean;
  baselineId: string | null; onBaseline: (id: string | null) => void;
  onBack: () => void; onRerun: (created: ValidationRunResponse, of: ValidationRunResponse) => void; onError: (error: unknown) => boolean;
};

/** One past batch: its questions and answers, compared with another batch when one is chosen (VALHISTUI639-001, VALCMP639-001). */
export function ValidationRunDetail({ apiFetch, projectId, run: listed, runs, canRun, baselineId, onBaseline, onBack, onRerun, onError }: Props) {
  const { t, format, locale, localize } = useI18n();
  const [filter, setFilter] = useState<"all" | "better" | "worse">("all");
  const [page, setPage] = useState(1);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState<"rerun" | "download" | "stop" | "retry" | null>(null);
  const [actionError, setActionError] = useState("");
  const working = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const last = useRef<ValidationRunResponse | null>(null);
  const readRun = useCallback(async (signal: AbortSignal) => {
    last.current = await readValidationRunUpdate(apiFetch, projectId, listed.id, last.current, signal);
    return last.current;
  }, [apiFetch, listed.id, projectId]);
  const current = useReadResource(readRun, listed.id, true, { keepData: true, poll: validationPollDelay, onError: (error) => { onError(error); } });
  const readBaseline = useCallback((signal: AbortSignal) => getProjectChatValidationRun(apiFetch, projectId, baselineId!, signal), [apiFetch, baselineId, projectId]);
  const baseline = useReadResource(readBaseline, baselineId, Boolean(baselineId), { onError: (error) => { onError(error); } });

  const run = current.data ?? listed;
  const earlier = baselineId ? baseline.data : null;
  const compared = useMemo<ComparedItem[]>(() => earlier ? compareRuns(run.items, earlier.items) : run.items.map((item) => ({ item, before: null, change: "unknown" })), [earlier, run.items]);
  const totals = CHANGES.map(([change, label]) => ({ change, label, count: compared.filter((entry) => entry.change === change).length }));
  const shown = earlier && filter !== "all" ? compared.filter((entry) => entry.change === filter) : compared;
  const pageCount = Math.max(1, Math.ceil(shown.length / ITEMS_PER_PAGE));
  const currentPage = Math.min(page, pageCount);
  const finished = validationRunFinished(run);
  const retryable = current.data ? retryableCount(current.data) : 0;
  const comparable = runs.filter((other) => other.id !== run.id && validationRunFinished(other));
  // The original of a rerun may be on a page of the list that is not loaded yet.
  if (earlier && !comparable.some((other) => other.id === earlier.id)) comparable.push(earlier);
  const labels = runLabels(comparable, locale, t("validationHistoryUnnamed"));
  const name = run.uploaded_file_name ?? t("validationHistoryUnnamed");

  async function act(kind: NonNullable<typeof busy>, action: () => Promise<void>) {
    if (working.current) return;  // a second click before the screen updates does nothing
    working.current = true;
    setBusy(kind);
    setActionError("");
    try {
      await action();
    } catch (error) {
      if (mounted.current && !onError(error)) setActionError(retrievalErrorMessage(error, t, format));
    } finally {
      working.current = false;
      if (mounted.current) setBusy(null);
    }
  }
  const rerun = () => act("rerun", async () => {
    const created = await createProjectChatValidationRun(apiFetch, projectId, rerunPayload(run));
    if (mounted.current) onRerun(created, run);
  });
  const stop = () => act("stop", async () => { await cancelProjectChatValidationRun(apiFetch, projectId, run.id); await current.reload(); });
  const retry = () => act("retry", async () => { await retryFailedProjectChatValidationItems(apiFetch, projectId, run.id); await current.reload(); });
  const download = () => act("download", async () => saveBlobAs(await downloadProjectChatValidationRunCsv(apiFetch, projectId, run.id), `nomosmart-validation-${run.id}.csv`));

  return <div className="validation-history-body">
    <div className="validation-history-toolbar">
      <button className="action-button secondary" onClick={onBack} type="button"><ArrowLeft size={16} /> {t("validationHistoryBack")}</button>
      <button className="action-button secondary" disabled={busy !== null || !current.data} onClick={() => void download()} type="button"><Download size={16} /> {t(busy === "download" ? "reportDownloading" : "validationHistoryDownload")}</button>
      {current.data && !finished ? <button className="action-button secondary" disabled={busy !== null} onClick={() => void stop()} type="button"><CircleStop size={16} /> {t(busy === "stop" ? "validationStopping" : "validationStop")}</button> : null}
      {canRun && retryable ? <button className="action-button secondary" disabled={busy !== null || confirming} onClick={() => void retry()} type="button"><RotateCcw size={16} /> {format("validationRetryFailed", { count: retryable })}</button> : null}
      {canRun ? <button className="action-button" disabled={busy !== null || confirming || !current.data || !finished} onClick={() => setConfirming(true)} type="button"><RotateCcw size={16} /> {t("validationRerun")}</button> : null}
    </div>
    <div className="validation-history-summary">
      <strong>{name}</strong>
      <span>{formatDateTime(run.created_at, locale)}</span>
      <ValidationRunScope run={run} />
      <StatusToneBadge status={run.status} />
      <span role="status">{format("validationHistoryProgress", { completed: run.completed_count + run.failed_count, total: run.total_count })}</span>
    </div>
    {confirming ? <FeedbackConfirm busy={busy === "rerun"} cancelLabel={t("cancel")} confirmLabel={t(busy === "rerun" ? "validationRerunStarting" : "validationRerunStart")} onCancel={() => setConfirming(false)} onConfirm={() => void rerun()} title={format("validationRerunConfirm", { count: run.total_count })}>
      {t("validationRerunHelp")}{namesSeveralDocuments(run) ? ` ${t("validationRerunWholeProject")}` : ""}
    </FeedbackConfirm> : null}
    {actionError ? <FeedbackMessage tone="error">{localize(actionError)}</FeedbackMessage> : null}
    {current.status === "error" ? <FeedbackMessage tone="error">{t("validationHistoryLoadFailed")} <button className="text-link" onClick={() => void current.reload()} type="button">{t("retry")}</button></FeedbackMessage> : null}
    <label className="validation-history-compare"><span>{t("validationCompareWith")}</span>
      <DropdownSelect onChange={(event) => { setPage(1); setFilter("all"); onBaseline(event.target.value || null); }} value={baselineId ?? ""}>
        <option value="">{t("validationCompareNone")}</option>
        {comparable.map((other) => <option key={other.id} value={other.id}>{labels.get(other.id)}</option>)}
        {baselineId && !labels.has(baselineId) ? <option value={baselineId}>{t("validationCompareOriginal")}</option> : null}
      </DropdownSelect>
    </label>
    {baselineId && baseline.status === "loading" ? <p role="status">{t("loadingData")}</p> : null}
    {baselineId && baseline.status === "error" ? <FeedbackMessage tone="error">{t("validationCompareFailed")} <button className="text-link" onClick={() => void baseline.reload()} type="button">{t("retry")}</button></FeedbackMessage> : null}
    {earlier && current.data ? <div aria-label={t("validationCompareFilter")} className="ws-segmented validation-history-filter" role="group">
      <button aria-pressed={filter === "all"} onClick={() => { setPage(1); setFilter("all"); }} type="button">{format("validationCompareAll", { count: compared.length })}</button>
      {totals.map(({ change, label, count }) => change === "better" || change === "worse"
        ? <button aria-pressed={filter === change} key={change} onClick={() => { setPage(1); setFilter(change); }} type="button">{t(label)} {count}</button>
        : <span key={change}>{t(label)} {count}</span>)}
    </div> : null}
    {!current.data && current.status === "loading" ? <p role="status">{t("loadingData")}</p> : null}
    {current.data && !shown.length ? <p role="status">{t("validationCompareEmpty")}</p> : null}
    <ol className="validation-history-items">
      {shown.slice((currentPage - 1) * ITEMS_PER_PAGE, currentPage * ITEMS_PER_PAGE).map(({ item, before, change }) => {
        const [, changeLabel, changeTone] = CHANGES.find(([key]) => key === change)!;
        return <li key={item.input_item_id}><details>
          <summary>
            <span className="validation-history-question">{item.input_ordinal}. {item.conversation_key ? `${format("validationScenarioTurnLabel", { key: item.conversation_key, turn: item.turn ?? 0 })} · ` : ""}{item.question}</span>
            <span className="validation-history-badges"><ResultBadge item={item} />{earlier ? <ToneBadge tone={changeTone}>{t(changeLabel)}</ToneBadge> : null}</span>
          </summary>
          <div className="validation-history-answer">
            {item.expected_answer ? <p><strong>{t("validationExpectedAnswer")}</strong> {item.expected_answer}</p> : null}
            {item.answer ? <ChatResponseEvidence answer={item.answer} answerFallback={t("projectChatNoBackendAnswer")} citations={item.citations} citationsLabel={t("citations")} idPrefix={`validation-history-${item.id}`} noCitationsLabel={t("projectChatNoVerifiableCitation")} />
              : <p>{item.status === "error" ? localize(operationalCodeMessage(item.error_code, t, format, "projectChatRetrievalFailed")) : t("validationNoAnswerYet")}</p>}
            <ValidationItemFigures item={item} />
            {earlier ? <div className="validation-history-before"><strong>{t("validationEarlierAnswer")}</strong> {before ? <><ResultBadge item={before} /><p>{before.answer ?? t("validationNoAnswerYet")}</p></> : t("validationNotInEarlier")}</div> : null}
          </div>
        </details></li>;
      })}
    </ol>
    {pageCount > 1 ? <Pagination canNext={currentPage < pageCount} canPrevious={currentPage > 1} className="report-pagination" nextLabel={t("reportNextPage")} onNext={() => setPage(currentPage + 1)} onPrevious={() => setPage(currentPage - 1)} previousLabel={t("reportPreviousPage")} summary={`${currentPage} / ${pageCount}`} /> : null}
  </div>;
}
