"use client";

import { DropdownSelect } from "@/components/DropdownSelect";
import { saveBlobAs } from "@/lib/download";
import { DataTable } from "@/components/DataTable";

import { FeedbackMessage, FeedbackSeverityBadge } from "@/components/FeedbackMessage";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, Download, LoaderCircle, Search } from "lucide-react";
import { AppShell, ForbiddenState, Panel } from "@/components/AppShell";
import { useAuth } from "@/components/AuthProvider";
import { reportRangeError } from "@/lib/reportRange";
import { downloadReportCsv, getReportApprovalStats, getReportFilterOptions, getReportSummary, type ReportApprovalStatsResponse, type ReportFilterOptionsResponse, type ReportSummaryResponse } from "@/lib/api";
import { formatCount } from "@/lib/numberFormat";
import { formatWaitDuration } from "@/lib/durationFormat";
import { formatShortDate } from "@/lib/dateFormat";
import { Pagination } from "@/components/Pagination";
import { useReadResource } from "@/lib/useReadResource";
import { useI18n, type TranslationKey } from "@/lib/i18nClient";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { setAskDraft } from "@/lib/askDraft";
import { reportCountValue } from "@/lib/reportExport";
import { formatReportCell } from "@/lib/reportFormatting";
import { reportDisplayValue, reportProjectLabel, reportSourceChannels, reportUsagePurposes } from "@/lib/reportDisplay";
import { buildReportFilename, normalizeReportCsvLocale, type CsvRow, type ReportTopic } from "@/lib/reportExport";
import { MODEL_TYPE_OPTIONS } from "@/lib/modelTypes";

type ReportTab = "overview" | "projects" | "references" | "documents" | "quality" | "models" | "alerts";
type ReportFilters = {
  dateFrom: string;
  dateTo: string;
  scope: string;
  project: string;
  modelType: string;
  usagePurpose: string;
  sourceChannel: string;
  usageStatus: string;
};

const REPORT_PAGE_SIZE = 20;

// CHG-495 M25: the 7 topic tabs and their own CSV exports stay; only the overview tab gets the new design.
const reportTabs: Array<{ id: ReportTab; label: TranslationKey }> = [
  { id: "overview", label: "reportTabOverview" },
  { id: "projects", label: "reportTabProjects" },
  { id: "references", label: "reportTabReferences" },
  { id: "documents", label: "reportTabDocuments" },
  { id: "quality", label: "reportTabQuality" },
  { id: "models", label: "reportTabModels" },
  { id: "alerts", label: "reportTabAlerts" }
];
/** CHG-495 M24 (compromise): quick ranges ending today, beside the kept custom from/to dates. */
const periodPresets = [7, 30, 90] as const;

const tabTopics: Record<ReportTab, ReportTopic[]> = {
  overview: ["system_overview"],
  projects: ["project_ranking", "owner_project_summary"],
  references: ["project_reference_ranking", "document_reference_ranking"],
  documents: ["document_pipeline_metrics"],
  quality: ["rag_quality_metrics", "validation_run_metrics", "unanswered_questions"],
  models: ["model_usage_metrics"],
  alerts: ["alert_metrics"]
};

export default function ReportsPage() {
  const { format, locale, localize, t } = useI18n();
  const { apiFetch, authReady, can, operationGuards } = useAuth();
  const dateFromRef = useRef<HTMLInputElement>(null);
  const canViewReports = can("Menu", "Reports", "view");
  const initialFilters = useMemo(() => defaultFilters(), []);
  const [activeTab, setActiveTab] = useState<ReportTab>("overview");
  const [draftFilters, setDraftFilters] = useState<ReportFilters>(initialFilters);
  const [appliedFilters, setAppliedFilters] = useState<ReportFilters>(initialFilters);
  const [appliedOptions, setAppliedOptions] = useState<{ options: ReportFilterOptionsResponse; identity: typeof operationGuards } | null>(null);
  const [responses, setResponses] = useState<Partial<Record<ReportTopic, ReportSummaryResponse>>>({});
  const [topicLoading, setTopicLoading] = useState<Partial<Record<ReportTopic, boolean>>>({});
  const [topicErrors, setTopicErrors] = useState<Partial<Record<ReportTopic, string>>>({});
  const [queryLoading, setQueryLoading] = useState(false);
  // FIX532-003: each manual query gets a new id so parts read outside the topic batch (approval statistics) read again,
  // even when the conditions are unchanged.
  const [manualQueryId, setManualQueryId] = useState(0);
  const [exportingTopics, setExportingTopics] = useState<Set<ReportTopic>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const queryGeneration = useRef(0);
  const queryBatch = useRef(0);
  const topicGeneration = useRef<Partial<Record<ReportTopic, number>>>({});
  const topicRequests = useRef<Partial<Record<ReportTopic, AbortController>>>({});
  const initialized = useRef(false);
  const messages = useRef({ t, format });
  useEffect(() => { messages.current = { t, format }; }, [t, format]);
  const filtersDirty = !sameFilters(draftFilters, appliedFilters);
  const hasReportData = Object.keys(responses).length > 0;
  // FIX532-004: the banner says "loading" only while a query runs; a finished query without data says it failed.
  const bannerState = queryLoading ? "loading" : hasReportData ? "data" : Object.values(topicErrors).some(Boolean) ? "failed" : "loading";

  const reportParams = useCallback((topic: ReportTopic, filters: ReportFilters, page = 1) => ({
    topic,
    dateFrom: filters.dateFrom,
    dateTo: filters.dateTo,
    scope: filters.scope,
    projectId: isUuid(filters.project) ? filters.project : null,
    page,
    pageSize: REPORT_PAGE_SIZE,
    modelType: filters.modelType,
    usagePurpose: filters.usagePurpose,
    sourceChannel: filters.sourceChannel,
    usageStatus: filters.usageStatus
  }), []);

  // OPT424-035: filter options are a read resource for the selected scope and session identity.
  const optionsScope = draftFilters.scope;
  const readOptions = useCallback((signal: AbortSignal) => getReportFilterOptions(apiFetch, optionsScope, signal), [apiFetch, optionsScope]);
  const optionsRead = useReadResource<ReportFilterOptionsResponse>(readOptions, operationGuards, authReady && canViewReports, {
    onStart: () => setError(null),
    onError: (reason) => setError(operationalErrorMessage(reason, messages.current.t, messages.current.format)),
  });
  const filterOptions = optionsRead.data;
  const optionsBinding = filterOptions ? { options: filterOptions, identity: operationGuards } : null;

  // Each topic request is aborted when a newer request for the topic or a new applied query starts.
  const beginTopicRequest = useCallback((topic: ReportTopic) => {
    topicRequests.current[topic]?.abort();
    const controller = new AbortController();
    topicRequests.current[topic] = controller;
    return controller.signal;
  }, []);
  const abortTopicRequests = useCallback(() => {
    for (const controller of Object.values(topicRequests.current)) controller?.abort();
  }, []);

  const queryTab = useCallback(async (tab: ReportTab, filters: ReportFilters, replace: boolean) => {
    // A new applied condition invalidates every old page, including its finally.
    if (replace) {
      abortTopicRequests();
      queryGeneration.current += 1;
      setResponses({});
      setTopicErrors({});
      setTopicLoading({});
    }
    const generation = queryGeneration.current;
    const batch = ++queryBatch.current;
    const topics = tabTopics[tab];
    setQueryLoading(true);
    setError(null);
    await Promise.allSettled(topics.map(async (topic) => {
      const request = (topicGeneration.current[topic] ?? 0) + 1;
      topicGeneration.current[topic] = request;
      const current = () => generation === queryGeneration.current && request === topicGeneration.current[topic];
      setTopicErrors((value) => ({ ...value, [topic]: undefined }));
      setTopicLoading((value) => ({ ...value, [topic]: true }));
      try {
        const result = await getReportSummary(apiFetch, reportParams(topic, filters), beginTopicRequest(topic));
        if (current()) setResponses((value) => ({ ...value, [topic]: result }));
      } catch (reason) {
        if (!current()) return;
        setResponses((value) => { const next = { ...value }; delete next[topic]; return next; });
        setTopicErrors((value) => ({ ...value, [topic]: operationalErrorMessage(reason, messages.current.t, messages.current.format) }));
      } finally {
        if (current()) setTopicLoading((value) => ({ ...value, [topic]: false }));
      }
    }));
    if (generation === queryGeneration.current && batch === queryBatch.current) setQueryLoading(false);
  }, [abortTopicRequests, apiFetch, beginTopicRequest, reportParams]);

  useEffect(() => {
    if (!authReady || !canViewReports || initialized.current) return;
    initialized.current = true;
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      setDraftFilters(initialFilters);
      setAppliedFilters(initialFilters);
      setActiveTab("overview");
      void queryTab("overview", initialFilters, true);
    });
    return () => {
      cancelled = true;
      initialized.current = false;
      queryGeneration.current += 1;
      queryBatch.current += 1;
      abortTopicRequests();
    };
  }, [abortTopicRequests, authReady, canViewReports, initialFilters, operationGuards, queryTab]);

  function changeScope(scope: string) {
    setDraftFilters((current) => ({ ...current, scope, project: "all" }));
  }

  async function applyQuery() {
    if (queryLoading) return;
    const rangeError = reportRangeError(draftFilters.scope, draftFilters.dateFrom, draftFilters.dateTo);  // CHG-608 REPORTRANGE608-002
    if (rangeError) {
      setError(t(rangeError));
      return;
    }
    setAppliedOptions(filterOptions?.selected_scope === draftFilters.scope ? optionsBinding : null);
    setAppliedFilters(draftFilters);
    setManualQueryId((value) => value + 1);
    await queryTab(activeTab, draftFilters, true);
  }

  async function changeTab(tab: ReportTab) {
    setActiveTab(tab);
    const missingTopic = tabTopics[tab].some((topic) => !responses[topic]);
    if (missingTopic) await queryTab(tab, appliedFilters, false);
  }

  async function changePage(topic: ReportTopic, page: number) {
    const generation = queryGeneration.current;
    const request = (topicGeneration.current[topic] ?? 0) + 1;
    topicGeneration.current[topic] = request;
    const current = () => generation === queryGeneration.current && request === topicGeneration.current[topic];
    setTopicLoading((value) => ({ ...value, [topic]: true }));
    setTopicErrors((value) => ({ ...value, [topic]: undefined }));
    try {
      const result = await getReportSummary(apiFetch, reportParams(topic, appliedFilters, page), beginTopicRequest(topic));
      if (current()) setResponses((value) => ({ ...value, [topic]: result }));
    } catch (reason) {
      if (current()) setTopicErrors((value) => ({ ...value, [topic]: operationalErrorMessage(reason, t, format) }));
    } finally {
      if (current()) setTopicLoading((value) => ({ ...value, [topic]: false }));
    }
  }

  async function downloadTopic(topic: ReportTopic) {
    const generation = queryGeneration.current;
    const filters = appliedFilters;
    const locale = normalizeReportCsvLocale(document.documentElement.lang);
    setExportingTopics((current) => new Set(current).add(topic));
    setTopicErrors((current) => ({ ...current, [topic]: undefined }));
    const blob = await downloadReportCsv(apiFetch, { ...reportParams(topic, filters), locale, page: undefined, pageSize: undefined })
      .catch((reason: Error) => {
        if (generation === queryGeneration.current) setTopicErrors((current) => ({ ...current, [topic]: operationalErrorMessage(reason, t, format) }));
        return null;
      });
    setExportingTopics((current) => {
      const next = new Set(current);
      next.delete(topic);
      return next;
    });
    if (!blob || generation !== queryGeneration.current) return;
    saveBlobAs(blob, buildReportFilename(topic, filters.dateFrom, filters.dateTo));
  }

  if (!canViewReports) {
    return <AppShell title={t("reports")}><ForbiddenState /></AppShell>;
  }

  const tableProps = (topic: ReportTopic) => ({
    response: responses[topic],
    loading: Boolean(topicLoading[topic]),
    error: topicErrors[topic],
    exporting: exportingTopics.has(topic),
    onPage: (page: number) => { void changePage(topic, page); },
    onExport: () => { void downloadTopic(topic); }
  });

  const activePreset = periodPresets.find((days) => sameFilters({ ...draftFilters, ...presetRange(days) }, draftFilters)) ?? null;
  const appliedProjectLabel = reportProjectLabel(appliedFilters.project, appliedOptions?.identity === operationGuards && appliedOptions.options.selected_scope === appliedFilters.scope ? appliedOptions.options : null, t);

  return (
    <AppShell title={t("reports")} subtitle={<>{formatShortDate(appliedFilters.dateFrom, locale)} – {formatShortDate(appliedFilters.dateTo, locale)}</>}>
      <p className="report-fixture-banner" role="status"><strong>{t(bannerState === "data" ? "reportLiveData" : bannerState === "failed" ? "reportLiveFailed" : "reportLiveLoading")}</strong><span>{t(bannerState === "data" ? "reportLiveDataHelp" : bannerState === "failed" ? "reportLiveFailedHelp" : "reportLiveLoadingHelp")}</span></p>
      {error ? <FeedbackMessage title={t("reportLoadFailed")}>{localize(error)}</FeedbackMessage> : null}

      <section className="report-filter-card" aria-label={t("reportFilterLabel")}>
        <div className="report-filter-bar">
          <div className="report-period">
            <span id="report-period-label">{t("reportPeriod")}</span>
            <div aria-labelledby="report-period-label" className="ws-segmented report-period-presets" role="group">
              {periodPresets.map((days) => <button aria-pressed={activePreset === days} key={days} onClick={() => setDraftFilters((current) => ({ ...current, ...presetRange(days) }))} type="button">{format("reportPeriodDays", { days })}</button>)}
              <button aria-pressed={activePreset === null} onClick={() => dateFromRef.current?.focus()} type="button">{t("reportPeriodCustom")}</button>
            </div>
          </div>
          <label><span>{t("reportDateFrom")}</span><input onChange={(event) => setDraftFilters((current) => ({ ...current, dateFrom: event.target.value }))} ref={dateFromRef} type="date" value={draftFilters.dateFrom} /></label>
          <label><span>{t("reportDateTo")}</span><input onChange={(event) => setDraftFilters((current) => ({ ...current, dateTo: event.target.value }))} type="date" value={draftFilters.dateTo} /></label>
          <label><span>{t("reportScope")}</span><DropdownSelect onChange={(event) => { changeScope(event.target.value); }} value={draftFilters.scope}>{(filterOptions?.scopes ?? [{ value: draftFilters.scope, project_count: 0 }]).map((option) => <option key={option.value} value={option.value}>{scopeLabel(option.value, t)} ({option.project_count})</option>)}</DropdownSelect></label>
          <label><span>{t("reportProject")}</span><DropdownSelect onChange={(event) => setDraftFilters((current) => ({ ...current, project: event.target.value }))} value={draftFilters.project}><option value="all">{t("reportAllAuthorizedProjects")}</option>{(filterOptions?.projects ?? []).map((option) => <option key={option.id} value={option.id}>{option.name}</option>)}</DropdownSelect></label>
          <button className="action-button report-query-button" disabled={queryLoading} onClick={() => { void applyQuery(); }} type="button"><Search size={16} />{queryLoading ? t("reportQueryLoading") : t("reportQuery")}</button>
        </div>
        <div className={`report-query-state${filtersDirty ? " dirty" : ""}`} aria-live="polite">
          <span>{filtersDirty ? t("reportFiltersPending") : t("reportFiltersApplied")}</span>
          <small>{t("reportAppliedRange")}{t("labelColon")}{appliedFilters.dateFrom} – {appliedFilters.dateTo}</small>
          <small className="report-applied-chip">{scopeLabel(appliedFilters.scope, t)}</small>
          <small className="report-applied-chip">{appliedProjectLabel}</small>
        </div>
      </section>

      <nav className="ws-tabs report-topic-tabs" aria-label={t("reportTopicTabs") }>
        {reportTabs.map((tab) => <button aria-current={activeTab === tab.id ? "true" : undefined} className="ws-tab" key={tab.id} onClick={() => { void changeTab(tab.id); }} type="button">{t(tab.label)}</button>)}
      </nav>

      {queryLoading ? <div className="report-query-loading" role="status"><LoaderCircle className="spin" size={20} /><div><strong>{t("reportQueryLoading")}</strong><span>{t("reportQueryLoadingHelp")}</span></div></div> : null}

      {activeTab === "models" ? <ModelFilterBar filters={draftFilters} loading={queryLoading} onChange={setDraftFilters} onQuery={applyQuery} /> : null}

      <section className="report-results" aria-busy={queryLoading}>
        {activeTab === "overview" ? <OverviewPanel filters={appliedFilters} manualQueryId={manualQueryId} projectLabel={appliedProjectLabel} table={tableProps("system_overview")} /> : null}
        {activeTab === "projects" ? <ProjectRankingPanel ranking={tableProps("project_ranking")} owner={tableProps("owner_project_summary")} /> : null}
        {activeTab === "references" ? <ReferencePanel projects={tableProps("project_reference_ranking")} documents={tableProps("document_reference_ranking")} /> : null}
        {activeTab === "documents" ? <DocumentPanel table={tableProps("document_pipeline_metrics")} /> : null}
        {activeTab === "quality" ? <QualityPanel questions={tableProps("unanswered_questions")} rag={tableProps("rag_quality_metrics")} validation={tableProps("validation_run_metrics")} /> : null}
        {activeTab === "models" ? <ModelPanel table={tableProps("model_usage_metrics")} /> : null}
        {activeTab === "alerts" ? <AlertPanel table={tableProps("alert_metrics")} /> : null}
      </section>
    </AppShell>
  );
}

type TableState = {
  response?: ReportSummaryResponse;
  loading: boolean;
  error?: string;
  exporting: boolean;
  onPage: (page: number) => void;
  onExport: () => void;
};

/** CHG-495 (A1Reports, overview only): period KPIs, weekly approvals and the operations table; the role scope card stays (K215). */
function OverviewPanel({ table, filters, manualQueryId, projectLabel }: { table: TableState; filters: ReportFilters; manualQueryId: number; projectLabel: string }) {
  const { t } = useI18n();
  const { apiFetch, authReady, operationGuards } = useAuth();
  const readStats = useCallback((signal: AbortSignal) => getReportApprovalStats(apiFetch, { dateFrom: filters.dateFrom, dateTo: filters.dateTo, scope: filters.scope, projectId: isUuid(filters.project) ? filters.project : null }, signal), [apiFetch, filters.dateFrom, filters.dateTo, filters.project, filters.scope]);
  const statsScope = useMemo(() => ({ operationGuards, manualQueryId }), [operationGuards, manualQueryId]);
  const stats = useReadResource<ReportApprovalStatsResponse>(readStats, statsScope, authReady);
  return <div className="report-overview">
    <ReportKpiStrip loading={table.loading} metrics={table.error ? undefined : table.response?.metrics} stats={stats.status === "ready" ? stats.data ?? undefined : undefined} statsFailed={stats.status === "error"} />
    <div className="report-overview-grid">
      <div className="report-overview-main">
        <ApprovalWeeklyChart failed={stats.status === "error"} loading={stats.status === "loading"} stats={stats.data ?? undefined} />
        <ReportPanel title={t("reportOperationsTrend")} badge={`${scopeLabel(filters.scope, t)} · ${projectLabel}`} table={table} columns={[["metric_key", t("reportColMetric")], ["metric_value", t("reportColValue")], ["date_from", t("reportColDateFrom")], ["date_to", t("reportColDateTo")]]} />
      </div>
      <details className="report-scope-card" open>
        <summary><span>{t("reportVisibleScope")}</span><ChevronDown aria-hidden="true" size={16} /></summary>
        <div className="report-scope-list"><article><strong>{t("reportRoleSystemAdmin")}</strong><span>{t("reportRoleSystemAdminHelp")}</span></article><article><strong>{t("reportRoleProjectOwner")}</strong><span>{t("reportRoleProjectOwnerHelp")}</span></article><article><strong>{t("reportRoleEditorViewer")}</strong><span>{t("reportRoleEditorViewerHelp")}</span></article><article><strong>{t("reportRoleReviewer")}</strong><span>{t("reportRoleReviewerHelp")}</span></article></div>
      </details>
    </div>
  </div>;
}

type MetricCards = ReportSummaryResponse["metrics"];

function metricValue(metrics: MetricCards | undefined, key: string) {
  const card = metrics?.find((item) => item.key === key);
  return card ? card.value : null;
}

/** Four period figures from the overview response (D495-11) and the approval statistics (D495-12). */
function ReportKpiStrip({ loading, metrics, stats, statsFailed }: { loading: boolean; metrics: MetricCards | undefined; stats: ReportApprovalStatsResponse | undefined; statsFailed: boolean }) {
  const { format, locale, t } = useI18n();
  const pending = loading && !metrics ? "…" : "—";
  const newDocuments = metricValue(metrics, "new_document_count");
  const previousDocuments = metricValue(metrics, "new_document_previous_count");
  const chats = metricValue(metrics, "recent_chat_count");
  const citedRate = metricValue(metrics, "recent_cited_chat_rate");
  // CHG-497 FEED497-001: absent when the period has no Public API feedback.
  const feedbackRate = metricValue(metrics, "public_feedback_positive_rate");
  const feedbackCount = metricValue(metrics, "public_feedback_count");
  let documentTrend = "";
  if (newDocuments !== null && previousDocuments !== null) {
    if (previousDocuments === 0) documentTrend = format("reportKpiPreviousCount", { count: formatCount(previousDocuments, locale) });
    else if (newDocuments === previousDocuments) documentTrend = t("reportKpiSameAsPrevious");
    else {
      const percent = Math.round(Math.abs(newDocuments - previousDocuments) / previousDocuments * 100);
      documentTrend = format(newDocuments > previousDocuments ? "reportKpiMoreThanPrevious" : "reportKpiFewerThanPrevious", { percent });
    }
  }
  const cells: Array<{ label: string; value: string; helper: string; tone?: "up" | "down" }> = [
    { label: t("reportKpiNewDocuments"), value: newDocuments === null ? pending : formatCount(newDocuments, locale), helper: documentTrend, tone: newDocuments !== null && previousDocuments !== null && previousDocuments > 0 && newDocuments !== previousDocuments ? newDocuments > previousDocuments ? "up" : "down" : undefined },
    { label: t("reportKpiApprovalsCompleted"), value: stats ? formatCount(stats.completed_count, locale) : statsFailed ? "—" : "…", helper: stats ? stats.average_wait_seconds === null ? t("reportKpiNoCompletedApprovals") : format("reportKpiAverageWait", { duration: formatWaitDuration(stats.average_wait_seconds, format) }) : statsFailed ? t("reportApprovalStatsFailed") : "" },
    { label: t("reportKpiChats"), value: chats === null ? pending : formatCount(chats, locale), helper: t("reportKpiInPeriod") },
    { label: t("reportKpiCitedRate"), value: citedRate === null ? (chats === 0 ? "—" : pending) : `${Math.round(citedRate * 100)}%`, helper: citedRate === null && chats === 0 ? t("reportKpiNoChats") : t("reportKpiCitedRateHelper") },
    { label: t("reportKpiFeedbackRate"), value: feedbackRate === null ? (metrics ? "—" : pending) : `${Math.round(feedbackRate * 100)}%`, helper: feedbackRate === null ? (metrics ? t("reportKpiNoFeedback") : "") : format("reportKpiFeedbackHelper", { count: formatCount(feedbackCount ?? 0, locale) }) }
  ];
  return <section aria-label={t("reportKpiLabel")} className="report-kpi-strip">
    {cells.map((cell) => <div className="report-kpi" key={cell.label}><span>{cell.label}</span><strong>{cell.value}</strong>{cell.helper ? <small className={cell.tone ? `is-${cell.tone}` : undefined}>{cell.helper}</small> : null}</div>)}
  </section>;
}

/** Weekly approved and returned decisions as a stacked bar chart in theme colours; the table below the chart gives the same figures to screen readers. */
function ApprovalWeeklyChart({ stats, loading, failed }: { stats: ReportApprovalStatsResponse | undefined; loading: boolean; failed: boolean }) {
  const { format, locale, t } = useI18n();
  const weeks = stats?.weekly ?? [];
  const max = Math.max(1, ...weeks.map((week) => week.approved + week.rejected));
  const returnRate = stats && stats.completed_count ? Math.round(stats.rejected_count / stats.completed_count * 1000) / 10 : null;
  const chartLabel = format("reportApprovalChartAria", { weeks: weeks.length, approved: stats?.approved_count ?? 0, returned: stats?.rejected_count ?? 0 });
  return <section aria-labelledby="report-approval-chart-title" className="report-chart-card">
    <header>
      <div>
        <h2 id="report-approval-chart-title">{t("reportApprovalChartTitle")}</h2>
        <p>{returnRate === null ? t("reportApprovalChartSubtitle") : format("reportApprovalChartReturnRate", { rate: returnRate })}</p>
      </div>
      <div aria-hidden="true" className="report-chart-legend"><span><i className="is-approved" />{t("reportApprovalApproved")}</span><span><i className="is-returned" />{t("reportApprovalReturned")}</span></div>
    </header>
    {failed ? <FeedbackMessage tone="error">{t("reportApprovalStatsFailed")}</FeedbackMessage>
      : loading && !stats ? <div className="report-table-loading" role="status"><LoaderCircle className="spin" size={20} /><span>{t("reportTableLoading")}</span></div>
      : !weeks.length || !stats?.completed_count ? <ReportEmptyState />
      : <>
        <div aria-label={chartLabel} className="report-bar-chart" role="img">
          {weeks.map((week) => <div className="report-bar-column" key={week.week_start} title={format("reportApprovalWeekTooltip", { week: formatShortDate(week.week_start, locale), approved: week.approved, returned: week.rejected })}>
            <div className="report-bar-stack">
              <span className="report-bar is-returned" style={{ height: `${week.rejected / max * 100}%` }} />
              <span className="report-bar is-approved" style={{ height: `${week.approved / max * 100}%` }} />
            </div>
            <small>{formatShortDate(week.week_start, locale)}</small>
          </div>)}
        </div>
        <table className="sr-only">
          <caption>{t("reportApprovalChartTitle")}</caption>
          <thead><tr><th scope="col">{t("reportApprovalWeek")}</th><th scope="col">{t("reportApprovalApproved")}</th><th scope="col">{t("reportApprovalReturned")}</th></tr></thead>
          <tbody>{weeks.map((week) => <tr key={week.week_start}><th scope="row">{formatShortDate(week.week_start, locale)}</th><td>{week.approved}</td><td>{week.rejected}</td></tr>)}</tbody>
        </table>
      </>}
  </section>;
}

function ProjectRankingPanel({ ranking, owner }: { ranking: TableState; owner: TableState }) {
  const { t } = useI18n();
  return <div className="content-grid"><ReportPanel title={t("reportProjectRanking")} table={ranking} columns={[["rank", t("reportColRank")], ["project_name", t("reportColProject")], ["active_documents", t("reportColActiveDocuments")], ["pipeline_runs", t("reportColPipelineRuns")], ["qa_count", t("reportColQa")], ["validation_runs", t("reportColValidation")], ["active_users_30d", t("reportColActiveUsers30d")], ["success_rate", t("reportColSuccessRate")]]} /><ReportPanel title={t("reportOwnerSummary")} table={owner} columns={[["project_name", t("reportColProject")], ["active_documents", t("reportColActiveDocuments")], ["pending_manager_review", t("reportColPendingManager")], ["pending_owner_review", t("reportColPendingOwner")], ["approved_unpublished", t("reportColApprovedUnpublished")], ["inbound_references", t("reportColReferenced")], ["outbound_references", t("reportColOutboundReferences")], ["open_alerts", t("reportColAlerts")]]} /></div>;
}

function ReferencePanel({ projects, documents }: { projects: TableState; documents: TableState }) {
  const { t } = useI18n();
  return <div className="content-grid"><ReportPanel title={t("reportProjectReferenceRanking")} table={projects} columns={[["rank", t("reportColRank")], ["source_project", t("reportColSourceProject")], ["reference_count", t("reportColReferenced")], ["target_project_count", t("reportColReferencingProjects")], ["referenced_document_count", t("reportColDocuments")], ["new_references_30d", t("reportColNew30d")], ["pending_source_events", t("reportColPending")], ["quality_score", t("reportColQualityScore")]]} /><ReportPanel title={t("reportDocumentReferenceRanking")} table={documents} columns={[["rank", t("reportColRank")], ["document_name", t("reportColSourceDocument")], ["source_project", t("reportColSourceProject")], ["reference_count", t("reportColReferenced")], ["target_project_count", t("reportColReferencingProjects")], ["active_version", t("reportColActiveVersion")], ["pending_sync_count", t("reportColPendingSync")], ["human_correct_rate", t("reportColCorrectRate")]]} /></div>;
}

function DocumentPanel({ table }: { table: TableState }) {
  const { t } = useI18n();
  return <div className="content-grid"><ReportPanel title={t("reportDocumentPipelineMetrics")} table={table} columns={[["project_name", t("reportColProject")], ["pipeline_runs", t("reportColPipelineRuns")], ["completed_runs", t("reportColCompleted")], ["failed_runs", t("reportColFailed")], ["retry_count", t("reportColRetry")], ["avg_pipeline_seconds", t("reportColAverageSeconds")], ["p95_pipeline_seconds", t("reportColP95Seconds")]]} /></div>;
}

function QualityPanel({ questions, rag, validation }: { questions: TableState; rag: TableState; validation: TableState }) {
  const { t, format } = useI18n();
  // CHG-639 REASK639-001: only where the reader may ask; the question box is filled in and the person sends it.
  const askable = new Set(questions.response?.askable_project_ids ?? []);
  const askAgain = askable.size ? (row: CsvRow) => {
    const [projectId, question] = [String(row.project_id), String(row.question)];
    return askable.has(projectId) ? <Link aria-label={format("reportAskAgainLabel", { question })} className="text-link" href={`/project/${projectId}/import?tab=chat`} onClick={() => setAskDraft(projectId, question)}>{t("reportAskAgain")}</Link> : null;
  } : undefined;
  return <><div className="content-grid two"><ReportPanel title={t("reportRagQuality")} table={rag} columns={[["project_name", t("reportColProject")], ["qa_count", t("reportColQaCount")], ["no_answer_rate", t("reportColNoAnswerRate")], ["cited_answer_rate", t("reportColCitedAnswerRate")], ["human_correct_rate", t("reportColHumanCorrectRate")]]} /><ReportPanel title={t("reportCsvBatchValidation")} table={validation} columns={[["project_name", t("reportColProject")], ["validation_runs", t("reportColBatchCount")], ["pass_rate", t("reportColPassRate")], ["failed_questions", t("reportColFailedQuestions")], ["manual_review_count", t("reportColManualReview")]]} /></div>
    <ReportPanel help={t("reportUnansweredQuestionsHelp")} title={t("reportUnansweredQuestions")} table={questions} columns={[["question", t("reportColQuestion")], ["gap_reason", t("reportColGapReason")], ["ask_count", t("reportColAskCount")], ["last_asked_at", t("reportColLastAskedAt")], ["project_name", t("reportColProject")]]} rowAction={askAgain} /></>;
}

function ModelPanel({ table }: { table: TableState }) {
  const { t } = useI18n();
  return <ReportPanel title={t("reportModelUsageCost")} table={table} columns={[["model_type", t("reportModelType")], ["ai_model_name", t("reportColModel")], ["provider", t("reportColProvider")], ["project_name", t("reportColProject")], ["usage_purpose", t("reportUsagePurpose")], ["call_count", t("reportColCalls")], ["success_count", t("reportColSuccess")], ["failure_count", t("reportColFailures")], ["native_pdf_documents", t("reportColNativePdfDocuments")], ["input_tokens", t("reportColInputTokens")], ["output_tokens", t("reportColOutputTokens")], ["total_tokens", t("reportColTotalTokens")], ["estimated_cost", t("reportColEstimatedCost")], ["currency", t("reportColCurrency")], ["avg_latency_ms", t("reportColAverageLatencyMs")], ["error_rate", t("reportColErrorRate")]]} />;
}

function AlertPanel({ table }: { table: TableState }) {
  const { t } = useI18n();
  return <ReportPanel title={t("reportAlertsPanel")} table={table} columns={[["level", t("reportColLevel")], ["alert_type", t("reportColType")], ["project_name", t("reportColProject")], ["count", t("reportColCount")], ["oldest_at", t("reportColOldestAt")]]} />;
}

function ReportPanel({ title, table, columns, badge, help, rowAction }: { title: string; table: TableState; columns: Array<[string, string]>; badge?: string; help?: string; rowAction?: (row: CsvRow) => ReactNode }) {
  const { localize, t } = useI18n();
  const response = table.response;
  return <Panel title={title} action={<div className="report-panel-actions">{badge ? <span className="report-scope-pill">{badge}</span> : null}<button aria-busy={table.exporting} className="action-button secondary report-export-button" disabled={table.exporting || table.loading} onClick={table.onExport} type="button">{table.exporting ? <LoaderCircle aria-hidden="true" className="spin" size={16} /> : <Download aria-hidden="true" size={16} />}<span>{table.exporting ? t("reportDownloading") : t("reportDownloadCsv")}</span></button></div>}>
    {help ? <p className="feature-summary">{help}</p> : null}
    {table.error ? <FeedbackMessage tone="error">{t("reportTableLoadFailed")}{t("labelColon")}{localize(table.error)}</FeedbackMessage> : null}
    {table.loading ? <div className="report-table-loading" role="status"><LoaderCircle className="spin" size={20} /><span>{t("reportTableLoading")}</span></div> : null}
    {!table.loading && response?.rows.length ? <ReportTable rows={response.rows as CsvRow[]} columns={columns} rowAction={rowAction} /> : null}
    {!table.loading && !response?.rows.length && !table.error ? <ReportEmptyState /> : null}
    {response ? <ReportPagination response={response} loading={table.loading} onPage={table.onPage} /> : null}
  </Panel>;
}

function ReportPagination({ response, loading, onPage }: { response: ReportSummaryResponse; loading: boolean; onPage: (page: number) => void }) {
  const { t } = useI18n();
  if (response.total_rows === 0) return null;
  return <Pagination canNext={!loading && response.page < response.total_pages} canPrevious={!loading && response.page > 1} className="report-pagination" nextLabel={t("reportNextPage")} onNext={() => onPage(response.page + 1)} onPrevious={() => onPage(response.page - 1)} previousLabel={t("reportPreviousPage")} summary={<>{t("reportPage")} {response.page} / {response.total_pages} · {t("reportRowsTotal")} {response.total_rows}</>} />;
}

function ModelFilterBar({ filters, loading, onChange, onQuery }: { filters: ReportFilters; loading: boolean; onChange: (filters: ReportFilters) => void; onQuery: () => Promise<void> }) {
  const { t } = useI18n();
  const update = (key: keyof ReportFilters, value: string) => onChange({ ...filters, [key]: value });
  return (
    <section className="report-filter-bar report-model-filter-bar" aria-label={t("reportModelFilterLabel")}>
      <label><span>{t("reportModelType")}</span><DropdownSelect onChange={(event) => update("modelType", event.target.value)} value={filters.modelType}><option value="">{t("reportFilterAll")}</option>{MODEL_TYPE_OPTIONS.map(([value, label]) => <option key={value} value={value}>{t(label)}</option>)}</DropdownSelect></label>
      <label><span>{t("reportUsagePurpose")}</span><DropdownSelect onChange={(event) => update("usagePurpose", event.target.value)} value={filters.usagePurpose}><option value="">{t("reportFilterAll")}</option>{reportUsagePurposes.map((value) => <option key={value} value={value}>{reportDisplayValue("usage_purpose", value, t)?.label}</option>)}</DropdownSelect></label>
      <label><span>{t("reportSourceChannel")}</span><DropdownSelect onChange={(event) => update("sourceChannel", event.target.value)} value={filters.sourceChannel}><option value="">{t("reportFilterAll")}</option>{reportSourceChannels.map((value) => <option key={value} value={value}>{reportDisplayValue("source_channel", value, t)?.label}</option>)}</DropdownSelect></label>
      <label><span>{t("reportUsageStatus")}</span><DropdownSelect onChange={(event) => update("usageStatus", event.target.value)} value={filters.usageStatus}><option value="">{t("reportFilterAll")}</option><option value="success">{t("reportUsageSuccess")}</option><option value="failed">{t("reportUsageFailed")}</option><option value="partial">{t("reportUsagePartial")}</option><option value="cancelled">{t("reportUsageCancelled")}</option></DropdownSelect></label>
      <button className="action-button report-query-button" disabled={loading} onClick={() => { void onQuery(); }} type="button"><Search size={16} />{loading ? t("reportQueryLoading") : t("reportQuery")}</button>
    </section>
  );
}

function ReportEmptyState() {
  const { t } = useI18n();
  return <div className="empty-state"><strong>{t("reportEmptyState")}</strong><span>{t("reportEmptyStateHelp")}</span></div>;
}

function ReportTable({ rows, columns, rowAction }: { rows: CsvRow[]; columns: Array<[string, string]>; rowAction?: (row: CsvRow) => ReactNode }) {
  const { locale, t } = useI18n();
  return <DataTable wrapClassName="report-table-wrap" rows={rows} rowKey={(_, index) => index} columns={[...columns.map(([key, label]) => ({ key, header: label, className: reportIdentityClass(key), cell: (row: CsvRow) =>
    (key === "ocr_pages" || key === "ocr_images" || key === "input_tokens" || key === "output_tokens" || key === "total_tokens" || key === "embedding_tokens") ? reportCountValue(row, key, { unknown: t("reportCountUnknown"), notApplicable: t("reportCountNotApplicable"), partial: t("reportCountPartial") }) : key === "level" ? <FeedbackSeverityBadge severity={String(row[key] ?? "info")} /> : (() => { const display = reportDisplayValue(key, row[key], t); return display ? <span className="report-coded-value"><span>{display.label}</span>{display.code ? <small>{display.code}</small> : null}</span> : formatReportCell(key, row[key], locale, t("reportCostNotProvided"), typeof row.metric_key === "string" ? row.metric_key : null); })() })), ...(rowAction ? [{ key: "action", header: t("reportColAction"), cell: rowAction }] : [])]} />;
}

function reportIdentityClass(key: string) {
  if (key === "model_type") return "report-sticky-identity report-sticky-model-type";
  if (key === "ai_model_name") return "report-sticky-identity report-sticky-model-name";
  return undefined;
}

/** The last `days` days ending today (local dates, as the date inputs use). */
function presetRange(days: number) {
  const end = new Date();
  const start = new Date(end);
  start.setDate(start.getDate() - (days - 1));
  const format = (date: Date) => [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, "0"),
    String(date.getDate()).padStart(2, "0")
  ].join("-");
  return { dateFrom: format(start), dateTo: format(end) };
}

function defaultFilters(): ReportFilters {
  return { ...presetRange(30), scope: "owner_projects", project: "all", modelType: "", usagePurpose: "", sourceChannel: "", usageStatus: "" };
}

function sameFilters(left: ReportFilters, right: ReportFilters) {
  return Object.keys(left).every((key) => left[key as keyof ReportFilters] === right[key as keyof ReportFilters]);
}

function scopeLabel(scope: string, t: (key: TranslationKey) => string) {
  const value = reportDisplayValue("scope", scope, t);
  return value?.code ? `${value.label} (${value.code})` : value?.label ?? t("reportUnknownScope");
}

function isUuid(value: string) {
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value);
}
