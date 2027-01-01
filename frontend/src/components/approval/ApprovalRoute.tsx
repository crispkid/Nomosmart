"use client";

import { useId } from "react";
import { Check, Clock3, History, Minus, X } from "lucide-react";
import { statusLabel } from "@/components/AppShell";
import type { ApprovalTaskDetail } from "@/lib/api";
import { formatShortDateTime } from "@/lib/dateFormat";
import { formatList } from "@/lib/listFormat";
import { useI18n, type TranslationKey } from "@/lib/i18nClient";
import { formatPersonName } from "@/lib/personName";
import { reviewWorkflow, type ReviewStepState } from "@/lib/reviewPresentation";

type Translate = (key: TranslationKey) => string;
type Person = { user_id?: string | null; given_name?: string | null; family_name?: string | null; display_name?: string; email?: string };
type Actors = { submitter?: Person | null; manager?: Person | null; owners?: Person[] };

function actorsOf(detail: ApprovalTaskDetail) {
  return (detail.evidence_manifest as { actors?: Actors } | null)?.actors;
}

/**
 * Submitter, manager and owner names for an approval, from the request and the evidence manifest.
 * UIFIX541-007 (REVIEW-023): a person without a recorded name shows a plain "name not available", never an ID prefix.
 */
export function approvalPeople(detail: ApprovalTaskDetail, locale: "zh" | "en", t: Translate) {
  const actors = actorsOf(detail);
  const unknown = t("approvalPersonUnavailable");
  const submitter = formatPersonName({ given_name: detail.request.submitter_given_name, family_name: detail.request.submitter_family_name, display_name: detail.request.submitter_name }, locale)
    || detail.request.submitter_email || unknown;
  const manager = actors?.manager
    ? formatPersonName(actors.manager, locale) || actors.manager.email || unknown
    : detail.task.assignee_user_id ? unknown : t("approvalOwnerGroup");
  const owners = actors?.owners?.map((owner) => formatPersonName(owner, locale) || owner.email || t("approvalProjectOwners")) ?? [t("approvalProjectOwners")];
  return { submitter, manager, owners };
}

type ReviewRecord = ApprovalTaskDetail["review_records"][number];

/**
 * The person who decided, matched against the people in the evidence manifest (UIFIX541-007). The manifest only
 * knows the people at submission; anyone else (a reassigned reviewer, an administrator) is named by the record.
 */
export function approvalReviewerName(detail: ApprovalTaskDetail, record: Pick<ReviewRecord, "reviewer_id" | "reviewer_name">, locale: "zh" | "en", t: Translate) {
  const actors = actorsOf(detail);
  const person = [actors?.submitter, actors?.manager, ...(actors?.owners ?? [])].find((item) => item?.user_id === record.reviewer_id);
  return (person && (formatPersonName(person, locale) || person.email)) || record.reviewer_name?.trim() || t("approvalPersonUnavailable");
}

export function approvalStageLabel(stage: string, t: Translate) {
  return stage === "owner_review" ? t("approvalStageOwnerReview") : t("approvalStageManagerReview");
}

/** Where the task stands: what it waits for while it is pending, otherwise its decision, or the publication. */
export function approvalTaskProgress(detail: Pick<ApprovalTaskDetail, "task" | "request">, t: Translate) {
  const stage = approvalStageLabel(detail.task.review_stage, t);
  if (detail.task.status === "pending") return `${t("pipelineWaiting")} ${stage}`;
  if (detail.request.status === "published") return statusLabel("published", t);
  return `${stage} · ${statusLabel(detail.task.status, t)}`;
}

type RouteState = ReviewStepState | "skipped";

function stateText(state: RouteState, t: Translate) {
  if (state === "complete") return t("approvalWorkflowApproved");
  if (state === "rejected") return t("statusReviewRejected");
  if (state === "cancelled") return t("approvalWorkflowCancelled");
  if (state === "current") return t("approvalWorkflowPendingReview");
  if (state === "skipped") return t("approvalRouteManagerSkipped");
  return t("approvalWorkflowNotStarted");
}

function StepIcon({ state }: { state: RouteState }) {
  if (state === "complete") return <Check aria-hidden="true" size={16} />;
  if (state === "rejected" || state === "cancelled") return <X aria-hidden="true" size={16} />;
  if (state === "current") return <Clock3 aria-hidden="true" size={16} />;
  if (state === "skipped") return <Minus aria-hidden="true" size={16} />;
  return null;
}

/**
 * CHG-495 C1 (K201): the two-stage route of this request — submitted, stage 1 manager, stage 2 project
 * owner, publish — with the latest decision time and comment (return reasons included) of each stage.
 * The four extraction stations stay on the document page. `showRecords` adds every review record.
 */
export function ApprovalRoute({ detail, showRecords = false }: { detail: ApprovalTaskDetail; showRecords?: boolean }) {
  const { locale, t, format } = useI18n();
  const titleId = useId();
  const people = approvalPeople(detail, locale, t);
  const workflow = reviewWorkflow(detail);
  const { submitted_at: submittedAt, published_at: publishedAt } = detail.request;
  const latest = (stage: string) => [...detail.review_records]
    .filter((record) => record.review_stage === stage && (!submittedAt || Date.parse(record.created_at) >= Date.parse(submittedAt)))
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0];
  const recordNote = (stage: string) => {
    const record = latest(stage);
    if (!record) return null;
    const time = formatShortDateTime(record.created_at, locale);
    return record.comment ? format("approvalRouteComment", { time, comment: record.comment }) : time;
  };
  // A decided stage names the person who decided; a waiting stage names who it waits for.
  const managerRecord = latest("manager_review"), ownerRecord = latest("owner_review");
  const originalManagerId = actorsOf(detail)?.manager?.user_id;
  // A waiting task that was handed over knows its new reviewer by id only.
  const handedOver = !managerRecord && detail.task.review_stage === "manager_review" && detail.task.status === "pending"
    && Boolean(originalManagerId && detail.task.assignee_user_id && detail.task.assignee_user_id !== originalManagerId);
  const originalManager = (handedOver || managerRecord && originalManagerId && managerRecord.reviewer_id !== originalManagerId)
    ? format("approvalRouteOriginalReviewer", { name: people.manager }) : null;
  const managerSkipped = detail.request.review_route === "project_owner_fallback" && !managerRecord;
  const steps: Array<{ key: string; label: string; person: string; original?: string | null; state: RouteState; note: string | null }> = [
    { key: "submitted", label: t("approvalRouteSubmitted"), person: people.submitter, state: "complete", note: formatShortDateTime(submittedAt, locale) },
    { key: "manager", label: t("approvalRouteManagerStage"), person: handedOver ? t("approvalRouteReassigned") : managerRecord && (originalManager || managerRecord.reviewer_name) ? approvalReviewerName(detail, managerRecord, locale, t) : people.manager, original: originalManager, state: managerSkipped ? "skipped" : workflow.manager, note: recordNote("manager_review") },
    { key: "owner", label: t("approvalRouteOwnerStage"), person: ownerRecord ? approvalReviewerName(detail, ownerRecord, locale, t) : formatList(people.owners, locale), state: workflow.owner, note: recordNote("owner_review") ?? (workflow.owner === "complete" ? null : t("approvalRouteAnyOwnerNote")) },
    {
      key: "publish", label: t("publish"), person: t("submitReviewAuthorizedRole"), state: workflow.publish,
      note: workflow.publish === "complete" ? [t("statusPublishedActive"), ...(publishedAt ? [formatShortDateTime(publishedAt, locale)] : [])].join(" · ") : workflow.publish === "current" ? t("statusPublishing") : t("approvalWorkflowPublishAfterApproval")
    }
  ];
  const records = detail.review_records;
  return (
    <section aria-labelledby={titleId} className="approval-side-card approval-route-card">
      <h3 id={titleId}><History aria-hidden="true" size={16} />{t("approvalRouteTitle")}</h3>
      <ol aria-label={t("approvalFlow")} className="approval-route">
        {steps.map((step) => <li className={`approval-route-step is-${step.state}`} key={step.key}>
          <span className="approval-route-marker"><StepIcon state={step.state} /></span>
          <div>
            <small>{step.label}</small>
            <strong>{step.person}</strong>
            <span className="approval-route-state">{step.key === "submitted" ? t("approvalWorkflowSubmitted") : step.key === "publish" ? step.note : stateText(step.state, t)}</span>
            {step.original ? <span className="approval-route-note">{step.original}</span> : null}
            {step.note && step.key !== "publish" ? <span className="approval-route-note">{step.note}</span> : null}
          </div>
        </li>)}
      </ol>
      {showRecords ? <details className="approval-route-records">
        <summary>{format("approvalRouteAllRecords", { count: records.length })}</summary>
        <ol className="approval-history">
          {records.length ? records.map((record) => <li key={record.id}>
            <strong>{approvalStageLabel(record.review_stage, t)} · {record.status === "approved" ? t("approvalWorkflowApproved") : record.status === "rejected" ? t("statusReviewRejected") : statusLabel(record.status, t)}</strong>
            <p>{approvalReviewerName(detail, record, locale, t)} · {formatShortDateTime(record.created_at, locale)} · {record.comment || t("approvalNoComment")}</p>
          </li>) : <li><strong>{t("approvalNoLiveReviewHistory")}</strong><p>{t("approvalNoLiveReviewHistoryHelp")}</p></li>}
        </ol>
      </details> : null}
    </section>
  );
}
