import type { SubmissionEvidenceResponse } from "@/lib/api";
import type { TranslationKey } from "@/lib/i18n";
import { operationalCodeMessage } from "@/lib/operationalMessages";

type Translate = (key: TranslationKey) => string;
type Format = (key: TranslationKey, params: Record<string, string | number>) => string;

/** The submission-evidence block reasons (backend `submission_evidence.py`) and their sentences. */
const SUBMISSION_BLOCK_KEYS: Partial<Record<string, TranslationKey>> = {
  project_archived: "submitReviewBlockProjectArchived", document_deleted: "submitReviewBlockDocumentDeleted",
  version_not_submission_ready: "submitReviewBlockVersionNotReady", pipeline_missing: "submitReviewBlockPipelineMissing",
  pipeline_not_submission_ready: "submitReviewBlockPipelineNotReady", pipeline_steps_incomplete: "submitReviewBlockPipelineSteps",
  graph_preview_not_ready: "submitReviewBlockGraphPreview", chunk_artifacts_not_ready: "submitReviewBlockChunkArtifacts",
  chunks_required: "submitReviewBlockChunksRequired", source_traceability_missing: "submitReviewBlockSourceTraceability",
  staging_index_not_ready: "submitReviewBlockStagingIndex", validation_running: "submitReviewBlockValidationRunning",
  validation_failed: "submitReviewBlockValidationFailed",
};

/** A version waiting at a station or past extraction is not "unfinished": its own status is the reason, with its title. */
const SUBMITTED_STATUS_KEYS: Partial<Record<string, readonly [title: TranslationKey, detail: TranslationKey]>> = {
  pending_manager_review: ["submitReviewSubmitted", "submitReviewBlockPendingManager"],
  pending_owner_review: ["submitReviewSubmitted", "submitReviewBlockPendingOwner"],
  approved: ["submitReviewSubmitted", "submitReviewBlockApproved"],
  publishing: ["submitReviewSubmitted", "submitReviewBlockApproved"],
  production_indexing: ["submitReviewSubmitted", "submitReviewBlockApproved"],
  graph_syncing: ["submitReviewSubmitted", "submitReviewBlockApproved"],
  active: ["submitReviewPublishedTitle", "submitReviewBlockPublished"],
  awaiting_confirmation: ["submitReviewBlocked", "knowledgeDetailStationsPending"],
  review_rejected: ["submitReviewBlocked", "submitReviewBlockReturned"],
  inactive: ["submitReviewBlocked", "submitReviewBlockInactive"],
};

/** The sentence of a version past extraction; null while it can still be prepared for review. */
export function submittedVersionKey(status: string | null | undefined): TranslationKey | null {
  return SUBMITTED_STATUS_KEYS[status ?? ""]?.[1] ?? null;
}

type EvidenceModel = { name?: string; type?: string };

/** The language model recorded with a version: the tagging model when the project has one, else its chat model. */
export function evidenceLanguageModel(models: EvidenceModel[]): string | undefined {
  return models.find((model) => model.type === "Chat" || model.type === "Tagging")?.name;
}

const ROUTE_REASON_KEYS: Partial<Record<string, TranslationKey>> = {
  manager_missing: "reviewRouteReasonManagerMissing", manager_inactive: "reviewRouteReasonManagerInactive",
  manager_not_eligible: "reviewRouteReasonManagerNotEligible", no_other_project_owner: "reviewRouteReasonNoOtherOwner",
};

export function reviewRouteReason(reason: string | null | undefined, t: Translate): string {
  return t(ROUTE_REASON_KEYS[reason ?? ""] ?? "submitReviewRouteUnavailable");
}

export type SubmissionReadinessState = "loading" | "error" | "blocked" | "ready";
type ReadinessEvidence = Pick<SubmissionEvidenceResponse, "next_stage_allowed" | "block_reasons" | "can_submit_review"> & {
  detail: { version: { status: string } };
  review_route?: { mode: string; reason: string | null } | null;
};

/**
 * UIFIX541-002: loading, load failure, blocked and ready are separate states. Ready means the person can submit now:
 * the version, the permission and the review route all allow it. A blocked version lists each reason in its own words
 * (unknown reasons get one plain sentence), never a loading text.
 */
export function submissionReadiness(
  evidence: ReadinessEvidence | null | undefined,
  loadFailed: boolean,
  t: Translate,
  format: Format,
): { state: SubmissionReadinessState; title: string; detail: string | null } {
  if (loadFailed) return { state: "error", title: t("submitReviewEvidenceUnavailable"), detail: null };
  if (!evidence) return { state: "loading", title: t("submitReviewLoadingEvidence"), detail: null };
  const submitted = SUBMITTED_STATUS_KEYS[evidence.detail.version.status];
  if (submitted) return { state: "blocked", title: t(submitted[0]), detail: t(submitted[1]) };
  const route = evidence.review_route;
  const reasons = [...new Set([
    ...(evidence.can_submit_review ? [] : [t("submitReviewPermissionDenied")]),
    ...evidence.block_reasons.map((reason) => {
      const key = SUBMISSION_BLOCK_KEYS[reason];
      return key ? t(key) : operationalCodeMessage(reason, t, format, "submitReviewBlockUnknown");
    }),
    ...(route?.mode !== "unavailable" ? [] : [route.reason === "no_other_project_owner" ? t("submitReviewNoOtherOwnerHelp")
      : format("submitReviewRouteUnavailableHelp", { reason: reviewRouteReason(route.reason, t) })]),
  ])];
  if (evidence.next_stage_allowed && !reasons.length) return { state: "ready", title: t("submitReviewReady"), detail: t("submitReviewReadyHelp") };
  return { state: "blocked", title: t("submitReviewBlocked"), detail: reasons.length ? reasons.join(" ") : t("submitReviewBlockUnknown") };
}
