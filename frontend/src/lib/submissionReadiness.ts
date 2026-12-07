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

export type SubmissionReadinessState = "loading" | "error" | "blocked" | "ready";

/**
 * UIFIX541-002: loading, load failure, blocked and ready are separate states. A blocked version lists each
 * reason in its own words (unknown reasons get one plain sentence), never a loading text.
 */
export function submissionReadiness(
  evidence: { next_stage_allowed: boolean; block_reasons: string[] } | null | undefined,
  loadFailed: boolean,
  t: Translate,
  format: Format,
): { state: SubmissionReadinessState; title: string; detail: string | null } {
  if (loadFailed) return { state: "error", title: t("submitReviewEvidenceUnavailable"), detail: null };
  if (!evidence) return { state: "loading", title: t("submitReviewLoadingEvidence"), detail: null };
  if (evidence.next_stage_allowed) return { state: "ready", title: t("submitReviewReady"), detail: t("submitReviewReadyHelp") };
  const reasons = [...new Set(evidence.block_reasons.map((reason) => {
    const key = SUBMISSION_BLOCK_KEYS[reason];
    return key ? t(key) : operationalCodeMessage(reason, t, format, "submitReviewBlockUnknown");
  }))];
  return { state: "blocked", title: t("submitReviewBlocked"), detail: reasons.length ? reasons.join(" ") : t("submitReviewBlockUnknown") };
}
