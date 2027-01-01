"use client";

import { resourcePageTitle } from "@/lib/browserTitle";

import { useFeedback } from "@/components/FeedbackProvider";
import { FeedbackMessage, FeedbackField } from "@/components/FeedbackMessage";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Modal } from "@/components/Modal";
import { AlertTriangle, BarChart3, Check, CheckCircle2, ChevronDown, CircleUserRound, Clock3, Download, FileText, Image as ImageIcon, MessageSquareText, Network, Send, ShieldCheck, Table2, Tags, UsersRound } from "lucide-react";
import { AppShell, StatusToneBadge, ToneBadge, statusLabel } from "@/components/AppShell";
import { sourceTypeLabel } from "@/components/projectImport/importDocumentModel";
import { pipelineStepLabel } from "@/lib/pipelineSteps";
import { useProjectName } from "@/lib/useProjectName";
import { useAuth } from "@/components/AuthProvider";
import { ChatResponseEvidence } from "@/components/ChatResponseEvidence";
import { getDocumentVersionSubmissionEvidence, getKnowledgeDetail, submitDocumentVersionReview, type ApprovalRequestResponse, type KnowledgeDetailResponse, type ProjectChatCitation, type ProjectChatRecordResponse, type SubmissionEvidenceResponse } from "@/lib/api";
import { t as translate } from "@/lib/i18n";
import { formatShortDateTime as formatDateTime } from "@/lib/dateFormat";
import { csvDocument } from "@/lib/csvExport";
import { datedCsvName, saveCsvFile } from "@/lib/download";
import { useReadResource } from "@/lib/useReadResource";
import { currentWorkingVersion, listDocumentVersions } from "@/lib/submissionVersion";
import { useI18n, type TranslationKey } from "@/lib/i18nClient";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { formatPersonName } from "@/lib/personName";
import { evidenceLanguageModel, reviewRouteReason, submissionReadiness } from "@/lib/submissionReadiness";


type Translate = (key: TranslationKey) => string;

function evaluationLabel(value: ProjectChatRecordResponse["evaluation"], t: Translate) {
  if (value === "correct") return t("submitReviewEvaluationCorrect");
  if (value === "needs_revision") return t("submitReviewEvaluationNeedsRevision");
  return t("submitReviewEvaluationNotEvaluated");
}

function citationSummary(record: ProjectChatRecordResponse) {
  return record.citations.map((citation) => `${citation.title ?? citation.document_id}|${citation.document_version_id}|${citation.chunk_id}${citation.page ? `|page ${citation.page}` : ""}`).join("; ");
}

export default function SubmitReviewPage() {
  const params = useParams<{ id: string; knowledgeId: string }>();
  const router = useRouter();
  const { apiFetch, authReady } = useAuth();
  const projectName = useProjectName(apiFetch, params.id, authReady);
  const { locale, format, localize } = useI18n();
  const t = useMemo<Translate>(() => (key) => translate(key, locale), [locale]);
  // OPT424-035: the submission evidence is one read resource bound to the route and session fetch.
  const route = JSON.stringify([params.id, params.knowledgeId]);
  // FEREQ538-001 (O9): the evidence already contains the knowledge detail; only the version id is read first.
  // Without a version list (or an empty one) the knowledge detail read returns the same id or error as before.
  const readEvidence = useCallback(async (signal: AbortSignal) => {
    let versionId: string | undefined;
    try {
      versionId = currentWorkingVersion(await listDocumentVersions(apiFetch, params.knowledgeId, signal), params.id, params.knowledgeId)?.id;
    } catch (error) {
      if (signal.aborted) throw error;
    }
    if (!versionId) versionId = (await getKnowledgeDetail(apiFetch, params.id, params.knowledgeId, signal)).version.id;
    return getDocumentVersionSubmissionEvidence(apiFetch, params.id, params.knowledgeId, versionId, signal);
  }, [apiFetch, params.id, params.knowledgeId]);
  const evidenceRead = useReadResource<SubmissionEvidenceResponse>(readEvidence, route, authReady, {
    keepData: true,
    // The document is released a few seconds after its last step; the page becomes ready by itself.
    poll: (result) => "data" in result && result.data.block_reasons.includes("document_processing_finalizing") ? 2000 : null,
  });
  const evidence = evidenceRead.data;
  const detail: KnowledgeDetailResponse | null = evidence?.detail ?? null;
  const chatRecords = useMemo<ProjectChatRecordResponse[]>(() => (evidence?.chat_records ?? []).map((record) => ({
    id: record.id,
    conversation_id: record.conversation_id,
    conversation_title: record.conversation_title,
    scope_mode: record.scope_mode as "document_staging" | "published" | null,
    selected_document_version_ids: record.selected_document_version_ids,
    question: record.question,
    answer: record.answer,
    citations: record.reference_docs as ProjectChatCitation[],
    evaluation: record.evaluation as ProjectChatRecordResponse["evaluation"],
    revision_suggestion: record.revision_suggestion,
    llm_model_id: null,
    prompt_version: null,
    token_usage: null,
    latency_ms: null,
    asked_at: record.asked_at,
    answered_at: record.answered_at
  })), [evidence]);
  const loadError = evidenceRead.status === "error" ? operationalErrorMessage(evidenceRead.error, t, format, "submitReviewLoadFailed") : null;
  const { notify } = useFeedback();
  const [submissionResult, setSubmissionResult] = useState<ApprovalRequestResponse | null>(null);
  // The submission is already saved; Escape takes the same single exit as the dialog action.
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [expandedConversationIds, setExpandedConversationIds] = useState<Set<string>>(() => new Set());
  const chatTestHref = `/project/${params.id}/knowledge/${params.knowledgeId}/chat-test`;
  const reviewRoute = evidence?.review_route ?? null;
  const routeUnavailable = reviewRoute?.mode === "unavailable";
  // UIFIX541-002: loading, load failure, blocked and ready are separate states; each block reason has its own sentence.
  const { state: readiness, title: readinessTitle, detail: readinessDetail } = submissionReadiness(evidence, Boolean(loadError), t, format);
  const canSubmitReview = readiness === "ready";

  useEffect(() => {
    if (!submissionResult) return;
    const timer = window.setTimeout(() => {
      router.push("/approve");
    }, 1800);
    return () => window.clearTimeout(timer);
  }, [router, submissionResult]);

  const conversations = useMemo(() => {
    const grouped = new Map<string, ProjectChatRecordResponse[]>();
    chatRecords.forEach((record) => {
      grouped.set(record.conversation_id, [...(grouped.get(record.conversation_id) ?? []), record]);
    });
    return Array.from(grouped.entries()).map(([id, records]) => ({
      id,
      title: records[0]?.conversation_title || records[0]?.question || t("submitReviewUntitledConversation"),
      updatedAt: records.map((record) => record.answered_at ?? record.asked_at).sort().at(-1) ?? "",
      turns: records
    }));
  }, [chatRecords, t]);

  const chunkCounts = useMemo(() => {
    const counts = { text: 0, image: 0, table: 0, chart: 0 };
    detail?.chunks.forEach((chunk) => {
      const type = String(chunk.content_type ?? "text").toLowerCase();
      if (type.includes("image")) counts.image += 1;
      else if (type.includes("table")) counts.table += 1;
      else if (type.includes("chart")) counts.chart += 1;
      else counts.text += 1;
    });
    return counts;
  }, [detail]);

  function downloadSubmissionChatRecords() {
    if (!chatRecords.length || !detail) return;
    const headers = ["conversation_id", "conversation_title", "question", "answer", "asked_at", "answered_at", "citations", "evaluation", "suggested_correction"];
    const rows = chatRecords.map((record) => [
      record.conversation_id,
      record.conversation_title ?? "",
      record.question,
      record.answer ?? "",
      record.asked_at,
      record.answered_at ?? "",
      citationSummary(record),
      record.evaluation,
      record.revision_suggestion ?? ""
    ]);
    saveCsvFile(csvDocument(headers, rows), datedCsvName(["nomosmart-submission-chat", detail.document.title, detail.version.version_label]));
  }

  function toggleConversation(conversationId: string) {
    setExpandedConversationIds((current) => {
      const next = new Set(current);
      if (next.has(conversationId)) next.delete(conversationId);
      else next.add(conversationId);
      return next;
    });
  }

  async function submitReview() {
    if (!detail) return;
    if (!canSubmitReview) {
      setSubmitError(readinessDetail);
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      if (!evidence) return;
      const response = await submitDocumentVersionReview(apiFetch, params.id, detail.document.id, detail.version.id, {
        evidence_revision: evidence.evidence_revision,
        lock_version: evidence.lock_version
      });
      setSubmissionResult(response);
      notify({ id: crypto.randomUUID(), scope: `document:${params.knowledgeId}`, tone: "success", title: "feedbackSubmitted" });
    } catch (error) {
      setSubmitError(operationalErrorMessage(error, t, format, "submitReviewFailed"));
    } finally {
      setSubmitting(false);
    }
  }

  const approvalSteps = [
    { label: t("submitReviewStepSubmitter"), person: t("submitReviewCurrentUser"), detail: t("submitReviewDocumentCreator"), icon: CircleUserRound, state: "current" },
    reviewRoute?.mode === "project_owner_fallback"
      ? { label: t("submitReviewStepManager"), person: t("submitReviewRouteWaived"), detail: t("submitReviewRouteFallbackDetail"), icon: ShieldCheck, state: "pending" }
      : reviewRoute?.mode === "unavailable"
        ? { label: t("submitReviewStepManager"), person: t("submitReviewRouteUnavailable"), detail: reviewRouteReason(reviewRoute.reason, t), icon: ShieldCheck, state: "next" }
        : { label: t("submitReviewStepManager"), person: reviewRoute?.reviewer?.display_name ?? t("submitReviewManagerFromDirectory"),
            detail: t("submitReviewFirstStage"),
            icon: ShieldCheck, state: "next" },
    { label: t("submitReviewStepOwner"), person: t("submitReviewAnyOwner"), detail: t("submitReviewSecondStage"), icon: UsersRound, state: "pending" },
    { label: t("publish"), person: t("submitReviewAuthorizedRole"), detail: t("submitReviewPublishDetail"), icon: CheckCircle2, state: "pending" }
  ] as const;
  const creator = evidence?.creator ? formatPersonName(evidence.creator, locale) || evidence.creator.email : null;
  const models = Object.values(evidence?.models ?? {});
  const modelName = (type: string) => models.filter((model) => model.type === type).map((model) => model.name).join(t("listSeparator")) || "-";
  // UIFIX541-003: statuses, steps and sources use their localized names, never API codes.
  const documentSource = detail ? sourceTypeLabel({ sourceType: detail.document.source_type, serviceSource: detail.document.service_source ? { serviceType: detail.document.service_source.service_type.toUpperCase() } as never : undefined }, t, format) : "";

  return (
    <AppShell title={t("submitForReview")}
      breadcrumb={[{ label: t("dashboard"), href: "/projects" }, { label: projectName ?? t("breadcrumbProjectFallback"), href: `/project/${params.id}/import` }, { label: detail?.document.title ?? t("knowledgeDetailTitle"), href: `/project/${params.id}/knowledge/${params.knowledgeId}` }, { label: t("chatTest"), href: chatTestHref }, { label: t("submitForReview") }]}
      subtitle={t("submitReviewSummaryHelp")}
      browserTitle={resourcePageTitle(t("submitForReview"), authReady && !loadError && evidence !== null ? detail?.document.title : null, authReady && !loadError && evidence !== null ? detail?.version.version_label : null)}>
      <div className="submission-page">
        <div className={`submission-readiness ${readiness}${readiness === "ready" ? " ready" : ""}`} role="status" aria-busy={readiness === "loading"}>
          {readiness === "ready" ? <CheckCircle2 size={18} /> : readiness === "loading" ? <Clock3 size={18} /> : <AlertTriangle size={18} />}
          <span><strong>{readinessTitle}</strong>{readinessDetail ? <small>{readinessDetail}</small> : null}</span>
        </div>
        {loadError ? <FeedbackMessage tone="error">{localize(loadError)}</FeedbackMessage> : null}

        {evidence ? <div className="submission-layout">
      <section className="submission-shell" aria-labelledby="submission-summary-title">
        <h2 className="sr-only" id="submission-summary-title">{t("submissionSummary")}</h2>
        <div className="submission-summary-grid">
          <section className="submission-section submission-document-section">
            <div className="submission-section-title"><FileText size={18} /><h3>{t("documentSummary")}</h3></div>
            <div className="submission-document-identity"><span className="submission-file-icon"><FileText size={20} /></span><div><strong>{detail?.document.title ?? "-"}</strong><small>{documentSource}</small></div><StatusToneBadge status={detail?.document.status ?? "processing"} /></div>
            <dl className="submission-detail-list">
              <div><dt>{t("projectImportCurrentVersion")}</dt><dd><strong>{detail?.version.version_label ?? "-"}</strong> · {detail ? statusLabel(detail.version.status, t) : "-"}</dd></div>
              <div><dt>{t("submitReviewDocumentCode")}</dt><dd className="submission-mono">{detail?.document.document_code ?? "-"}</dd></div>
              <div><dt>{t("approvalCreator")}</dt><dd>{creator ?? t("approvalPersonUnavailable")}</dd></div>
              <div><dt>{t("projectImportSortUpdatedAt")}</dt><dd>{formatDateTime(detail?.document.updated_at, locale)}</dd></div>
              <div><dt>{t("labelStagingIndex")}</dt><dd className="submission-positive"><CheckCircle2 size={16} /> {detail?.pipeline ? statusLabel(detail.pipeline.status, t) : t("pipelineNotStarted")}</dd></div>
            </dl>
            <small className="submission-section-note">{detail?.pipeline?.status === "submission_ready" ? t("submitReviewStagingReady") : t("submitReviewLiveBackendSummary")}</small>
          </section>

          <section className="submission-section submission-extraction-section">
            <div className="submission-section-title"><Tags size={18} /><h3>{t("extractionSummary")}</h3></div>
            <div className="submission-metrics">
              <span className="submission-metric-total"><MessageSquareText size={16} /><strong>{detail?.chunks.length ?? 0}</strong><small>{t("submitReviewTotalChunks")} · {t("labelLiveChunks")}</small></span>
              <span><FileText size={16} /><strong>{chunkCounts.text}</strong><small>{t("submitReviewText")}</small></span>
              <span><ImageIcon size={16} /><strong>{chunkCounts.image}</strong><small>{t("submitReviewImage")}</small></span>
              <span><Table2 size={16} /><strong>{chunkCounts.table}</strong><small>{t("submitReviewTable")}</small></span>
              <span><BarChart3 size={16} /><strong>{chunkCounts.chart}</strong><small>{t("labelChart")}</small></span>
            </div>
            <dl className="submission-model-list station-summary-list"><div><dt>{t("evidenceReferenceCount")}</dt><dd>{evidence?.reference_summary?.total ?? 0}</dd></div><div><dt>{t("evidenceUnresolvedReferenceCount")}</dt><dd>{evidence?.reference_summary?.unresolved ?? 0}</dd></div><div><dt>{t("evidenceOverlapGroupCount")}</dt><dd>{evidence?.overlap_group_count ?? 0}</dd></div></dl>
            <dl className="submission-model-list"><div><dt>LLM</dt><dd>{evidenceLanguageModel(models) ?? "-"}</dd></div><div><dt>{t("reportModelTypeEmbedding")}</dt><dd>{modelName("Embedding")}</dd></div><div><dt>{t("approvalAverageConfidence")}</dt><dd>{evidence?.average_confidence != null ? `${Math.round(evidence.average_confidence * 100)}%` : "-"}</dd></div></dl>
            <dl className="submission-model-list"><div><dt>{t("labelPipeline")}</dt><dd>{detail?.pipeline ? statusLabel(detail.pipeline.status, t) : t("pipelineNotStarted")}</dd></div><div><dt>{t("pipelineCurrentStep")}</dt><dd>{detail?.pipeline?.current_step_name ? pipelineStepLabel(detail.pipeline.current_step_name, t) : "-"}</dd></div><div><dt>{t("submitReviewProgress")}</dt><dd>{detail?.pipeline?.progress_percent ?? 0}%</dd></div></dl>
          </section>

          <section className="submission-section submission-graph-section">
            <div className="submission-section-heading"><div className="submission-section-title"><Network size={18} /><h3>{t("graphSummary")}</h3></div><ToneBadge tone="accent">{t("labelLiveEvidence")}</ToneBadge></div>
            <div className="submission-metrics graph-summary-row">
              <span><FileText size={16} /><small>{t("labelDocument")}</small><strong>1</strong><em>{t("submitReviewDocumentNode")}</em></span>
              <span><MessageSquareText size={16} /><small>{t("labelChunk")}</small><strong>{evidence?.graph.chunk_count ?? 0}</strong><em>{t("submitReviewChunkNode")}</em></span>
              <span><Tags size={16} /><small>{t("approvalGraphTag")}</small><strong>{evidence?.tag_count ?? 0}</strong><em>{t("approvalTagNode")}</em></span>
              <span><Network size={16} /><small>{t("graphExplorerNodeCount")}</small><strong>{evidence?.graph.node_count ?? "—"}</strong></span>
              <span><Network size={16} /><small>{t("graphExplorerEdgeCount")}</small><strong>{evidence?.graph.edge_count ?? "—"}</strong></span>
            </div>
            <div className="submission-graph-detail"><p><CheckCircle2 size={16} /><span><strong>{t("submitReviewSourceTraceability")}</strong><small>{t("submitReviewSourceTraceabilityHelp")}</small></span></p></div>
          </section>

          <section className="submission-section submission-chat-section">
            <div className="submission-section-heading">
              <div className="submission-section-title"><MessageSquareText size={18} /><h3>{t("chatTestSummary")}</h3><ToneBadge tone="neutral" className="submission-count-badge">{format("submitReviewConversationGroups", { count: conversations.length })}</ToneBadge></div>
              <button className="action-button secondary" disabled={!chatRecords.length} onClick={downloadSubmissionChatRecords} type="button"><Download size={16} /> {t("downloadConversation")}</button>
            </div>
            {!conversations.length ? <div className="chat-empty-state"><MessageSquareText size={20} /><span>{t("submitReviewNoChatEvidence")}</span></div> : null}
            <div className="submission-conversation-list">
              {conversations.map((conversation) => {
                const expanded = expandedConversationIds.has(conversation.id);
                const evaluationCounts = conversation.turns.reduce((counts, turn) => ({ ...counts, [turn.evaluation]: counts[turn.evaluation] + 1 }), { correct: 0, needs_revision: 0, not_evaluated: 0 });
                return (
                  <article className={`submission-conversation-group${expanded ? " expanded" : ""}`} key={conversation.id}>
                    <button aria-controls={`${conversation.id}-turns`} aria-expanded={expanded} className="submission-conversation-toggle" onClick={() => toggleConversation(conversation.id)} type="button">
                      <span className="submission-conversation-main"><MessageSquareText size={18} /><span><strong>{conversation.title}</strong><small>{detail?.document.title ?? ""}</small></span></span>
                      <span className="submission-conversation-summary"><span>{format("submitReviewTurnCount", { count: conversation.turns.length })}</span><span>{t("submitReviewEvaluationCorrect")} {evaluationCounts.correct}</span><span>{t("submitReviewEvaluationNeedsRevision")} {evaluationCounts.needs_revision}</span><span>{t("submitReviewEvaluationNotEvaluated")} {evaluationCounts.not_evaluated}</span><span><Clock3 size={16} /> {formatDateTime(conversation.updatedAt, locale)}</span></span>
                      <ChevronDown className="submission-conversation-chevron" size={18} />
                    </button>
                    {expanded ? <div className="submission-chat-list" id={`${conversation.id}-turns`}>{conversation.turns.map((record, index) => <article key={record.id}><div className="submission-chat-question"><span>Q{index + 1}</span><strong>{record.question}</strong><span className={`review-evaluation ${record.evaluation}`}>{evaluationLabel(record.evaluation, t)}</span></div><ChatResponseEvidence answer={record.answer} answerContainerClassName="submission-chat-answer" answerFallback={t("submitReviewNoBackendAnswer")} answerLabel={t("submitReviewAnswer")} citations={record.citations} citationsContainerClassName="submission-chat-citations" citationsLabel={t("submitReviewCitations")} idPrefix={`submit-review-${record.id}`} noCitationsLabel={t("projectChatNoBackendCitation")} /><footer><span><Clock3 size={16} /> {t("submitReviewAsked")} {formatDateTime(record.asked_at, locale)} · {t("submitReviewAnswered")} {formatDateTime(record.answered_at, locale)}</span>{record.evaluation === "needs_revision" ? <p><strong>{t("submitReviewRevisionSuggestion")}{t("labelColon")}</strong>{record.revision_suggestion}</p> : <p>{record.evaluation === "not_evaluated" ? t("submitReviewPendingManualEvaluation") : t("submitReviewManualEvaluationCompleted")}</p>}</footer></article>)}</div> : null}
                  </article>
                );
              })}
            </div>
          </section>
        </div>
      </section>

        <aside className="submission-sidebar">
        <section className="submission-workflow" aria-labelledby="submission-workflow-title">
          <div className="submission-section-title"><ShieldCheck size={18} /><h3 id="submission-workflow-title">{t("approvalFlow")}</h3></div>
          <ol>{approvalSteps.map((step) => { const Icon = step.icon; return <li className={`workflow-step ${step.state}${step.state === "next" && routeUnavailable ? " blocked" : ""}`} key={step.label}><span className="workflow-step-icon">{step.state === "current" ? <Check size={16} /> : <Icon size={16} />}</span><div><small>{step.label}</small><strong>{step.person}</strong><span>{step.detail}</span></div></li>; })}</ol>
          <p className="submission-route-note">{t("submitReviewRouteReadOnly")}</p>
        <footer className="submission-actions">
          <p><ShieldCheck size={18} /><span>{t("submitReviewLockHelp")}</span></p>
          {readiness === "blocked" ? <FeedbackField>{readinessDetail}</FeedbackField> : null}
          {submitError ? <FeedbackField>{localize(submitError)}</FeedbackField> : null}
          <button className="action-button" disabled={submitting || !detail || !canSubmitReview} onClick={() => { void submitReview(); }} type="button"><Send size={18} /> {submitting ? t("submitReviewSubmitting") : t("submitReview")}</button>
        </footer>
        </section>
        </aside>
        </div> : null}
      </div>

      {submissionResult ? (
        <Modal onEscape={() => router.push("/approve")} aria-labelledby="submission-success-title" className="modal-panel submission-success-modal">
            <div className="modal-header">
              <div className="submission-success-title">
                <span><CheckCircle2 size={20} /></span>
                <div>
                  <p className="eyebrow">{t("submitReviewSubmissionCompleted")}</p>
                  <h2 id="submission-success-title">{t("submittedNextStage")}</h2>
                </div>
              </div>
            </div>
            <p>{t("submitReviewSuccessHelp")}</p>
            <dl className="submission-success-detail">
              <div>
                <dt>{t("submitReviewNextStageLabel")}</dt>
                <dd>{submissionResult.review_route === "project_owner_fallback" ? t("submitReviewNextStageOwnerFallback") : t("submitReviewNextStageManagerReview")}</dd>
              </div>
              <div>
                <dt>{t("submitReviewTaskIdLabel")}</dt>
                <dd>{submissionResult.current_task_id ?? "-"}</dd>
              </div>
              <div>
                <dt>{t("submitReviewDocumentVersionLabel")}</dt>
                <dd>{submissionResult.document_title ?? detail?.document.title ?? "-"}</dd>
                <small>{submissionResult.version_label ?? detail?.version.version_label ?? "-"}</small>
              </div>
              <div>
                <dt>{t("submitReviewRequestStatusLabel")}</dt>
                <dd>{statusLabel(submissionResult.status, t)}</dd>
                <small>{formatDateTime(submissionResult.submitted_at, locale)}</small>
              </div>
            </dl>
            <p className="submission-redirect-note"><Clock3 size={16} /> {t("submitReviewRedirectingToWorkspace")}</p>
            <div className="modal-actions"><button className="action-button" onClick={() => router.push("/approve")} type="button">{t("submitReviewGoToApprovalCenter")}</button></div>
          </Modal>
      ) : null}
    </AppShell>
  );
}
