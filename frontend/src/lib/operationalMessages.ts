import type { ApiError } from "@/lib/api";
import type { TranslationKey } from "@/lib/i18n";
import { OCR_NATIVE_ERROR_KEYS } from "./ocrPresentation.ts";
import { MutationOutcomeUnknown, TransportError, UiValidationError } from "./transportError.ts";

type Translate = (key: TranslationKey) => string;
type Format = (key: TranslationKey, params: Record<string, string | number>) => string;

const codeTranslationKeys: Partial<Record<string, TranslationKey>> = {
  ...OCR_NATIVE_ERROR_KEYS,
  // CHG-452 REVDEL452-001/002: a document under review cannot be deleted.
  document_review_pending: "documentDeleteReviewPending",
  // CHG-442 REN442-001/004: document names.
  document_title_invalid: "documentTitleInvalid",
  document_title_duplicate: "documentTitleDuplicateGeneric",
  document_rename_reference: "documentRenameReference",
  station_not_ready: "stationNotReadyError",
  station_reopen_unavailable: "stationReopenUnavailableError",
  station_reopen_required: "stationReopenRequiredError",
  station_revision_unavailable: "stationRevisionUnavailableError",
  content_edit_station_reopen_required: "contentEditStationReopenRequired",
  content_edit_station_revision_required: "contentEditStationRevisionRequired",
  manual_chunk_duplicate_range: "manualChunkDuplicateRange",
  archive_work_stop_unconfirmed: "archiveWorkStopUnconfirmed",
  archive_work_scope_changed: "archiveWorkStopUnconfirmed",
  file_processing_policy_version_invalid: "fileProcessingPolicyInvalid",
  file_processing_alias_conflict: "fileProcessingPolicyInvalid",
  file_processing_policy_migration_required: "fileProcessingPolicyInvalid",
  // CHG-425 FIX425-008: an uninitialized policy names its own cause.
  file_processing_policy_missing: "fileProcessingPolicyMissing",
  // CHG-426 REL426-019: review waits until the worker has finalized the document execution.
  document_processing_finalizing: "documentProcessingFinalizing",
  // CHG-425 FIX425-004 / FIX425-005: connection tests separate missing model, credential and rejected request.
  model_not_available: "modelNotAvailable",
  model_authentication_failed: "modelAuthenticationFailed",
  model_invocation_rejected: "modelInvocationRejected",
  embedding_dimension_mismatch: "embeddingDimensionMismatch",
  openai_chat_completions_unsupported: "openAiChatCompletionsUnsupported",
  // CHG-608 REPORTRANGE608-001 / REPORTTIMEOUT608-001: system report range and report query timeout.
  report_date_range_too_long: "reportRangeTooLong",
  report_query_timeout: "reportQueryTimeout",
  // CHG-467 REVROUTE467-004/006/010/011: review routing, self-review and approval administration errors.
  review_route_unavailable: "reviewRouteUnavailableError",
  approval_self_review_forbidden: "approvalSelfReviewForbidden",
  approval_reassign_target_invalid: "approvalReassignTargetInvalid",
  approval_reassign_stage_unsupported: "approvalReassignStageUnsupported",
  approval_administration_reason_required: "approvalAdministrationReasonRequired",
  approval_filter_invalid: "approvalFilterInvalid",
  approval_filter_conflict: "approvalFilterConflict",
  unsupported_upload_type: "uploadModalHelp",
  remote_file_unavailable: "remoteFileUnavailable",
  remote_operation_unsupported: "remoteOperationUnsupported",
  invalid_file_signature: "uploadInvalidContent",
  notification_business_action_required: "notificationBusinessActionRequired",
  model_usage_persistence_unconfirmed: "modelUsagePersistenceUnconfirmed",
  embedding_build_in_progress: "embeddingBuildInProgress",
  embedding_build_provider_result_unknown: "embeddingBuildResultUnknown",
  embedding_usage_identity_conflict: "modelUsagePersistenceUnconfirmed",
  query_usage_identity_conflict: "queryUsageIdentityConflict",
  chunk_atomic_unit_too_large: "chunkAtomicUnitTooLarge",
  chunk_model_capacity_unavailable: "chunkModelCapacityUnavailable",
  chunk_source_unresolved: "chunkSourceUnresolved",
  ocr_token_settings_missing: "ocrTokenSettingsMissing",
  ocr_token_settings_invalid: "ocrTokenSettingsInvalid",
  ocr_token_settings_conflict: "ocrTokenSettingsConflict",
  ocr_page_output_limit_exceeded: "ocrPageOutputLimitExceeded",
  ocr_document_output_budget_exhausted: "ocrDocumentOutputBudgetExhausted",
  ocr_pdf_page_incomplete: "ocrImagePageIncomplete",
  ocr_pdf_usage_missing: "ocrTokenUsageUnknown",
  ocr_partial_retry_requires_review: "ocrImagePartialReview",
  ocr_image_provider_result_unknown: "ocrImageResultUnknown",
  ocr_image_receipt_conflict: "ocrImageReceiptConflict",
  ocr_model_snapshot_changed: "ocrModelSnapshotChanged",
  content_edit_conflict: "contentEditConflict",
  content_edit_too_large: "contentEditTooLarge",
  document_text_too_large: "documentTextTooLarge",
  content_update_provider_result_unknown: "contentEditModelUnknown",
  chunk_content_source_unresolved: "contentEditSelectionUnavailable",
  content_edit_legacy_chunk_conflict: "contentEditLegacyConflict",
  upload_request_too_large: "uploadRequestTooLarge",
  upload_capacity_exhausted: "uploadCapacityExhausted",
  upload_receive_timeout: "uploadReceiveTimeout",
  upload_temporary_storage_unavailable: "uploadTemporaryStorageUnavailable",
  chunk_artifacts_not_ready: "projectChatVectorIndexNotReady",
  published_index_evidence_invalid: "publishedIndexEvidenceInvalid",
  chunk_delete_reference_conflict: "knowledgeDetailDeleteChunkReferenceConflict",
  conversation_read_only: "chatConversationWriteDenied",
  previous_response_not_latest: "chatPreviousNotLatest",
  conversation_mode_mismatch: "chatConversationModeMismatch",
  previous_response_not_found: "chatPreviousNotFound",
  previous_turn_failed: "validationBlockedPreviousTurn",
  validation_scenario_invalid: "validationScenarioInvalid",
  conversation_busy: "chatConversationBusy",
  conversation_identity_conflict: "chatConversationIdentityConflict",
  conversation_not_found: "apiNotFound",
  conversation_scope_locked: "projectChatScopeChangedWarning",
  project_editor_archive_forbidden: "chatEditorArchiveDenied",
  application_access_denied: "applicationAccessDeniedDescription",
  archive_confirmation_required: "apiConflict",
  authentication_required: "apiUnauthorized",
  invalid_project_model: "projectsModelConfigurationRequired",
  model_credential_required: "apiConfigurationRequired",
  model_credential_invalid: "systemModelCredentialInvalid",
  runtime_secret_unavailable: "systemCredentialReferenceUnavailable",
  runtime_secret_reference_denied: "systemCredentialReferenceDenied",
  legacy_model_credential_forbidden: "systemLegacyCredentialForbidden",
  permission_denied: "apiForbidden",
  project_archived: "projectArchivedNotice",
  active_manifest_required: "projectChatActiveManifestRequired",
  document_update_working_version_exists: "documentUpdateWorkingVersionExists",
  input_too_long: "chatQuestionTooLong",
  project_model_configuration_required: "projectsModelConfigurationRequired",
  project_model_pair_required: "projectsModelPairRequired",
  // CHG-510 TAGM510-003 / PRMT510-002 / PMOD510-004: Tagging model, project prompt and model-in-use errors.
  tagging_model_required: "taggingModelRequired",
  project_prompt_owner_only: "projectPromptOwnerOnly",
  prompt_trial_model_required: "promptTrialModelRequired",
  prompt_trial_input_required: "promptTrialInputRequired",
  model_in_use: "modelInUse",
  // CHG-511 REEMB511-001..011 / MDEP511-003: Embedding change and vector rebuild errors.
  embedding_rebuild_consent_required: "rebuildConsentRequired",
  embedding_rebuild_blocked_reviews: "rebuildBlockedReviews",
  embedding_rebuild_blocked_processing: "rebuildBlockedProcessing",
  embedding_rebuild_chunks_incompatible: "rebuildBlockedChunks",
  embedding_rebuild_in_progress: "rebuildBlockedOtherHidden",
  embedding_rebuild_estimate_required: "rebuildEstimateRequired",
  embedding_rebuild_estimate_not_ready: "rebuildEstimateNotReady",
  embedding_rebuild_estimate_stale: "rebuildEstimateStale",
  embedding_rebuild_upgrade_restart: "rebuildUpgradeRestart",
  embedding_change_single_project_only: "projectSettingsEmbeddingElsewhere",
  embedding_model_unchanged: "embeddingChangeUnchanged",
  project_embedding_rebuild_running: "rebuildLockTitle",
  // CHG-513 SYSPERM513-004/005: refusals that prevent permission self-escalation.
  permission_matrix_admin_only: "permissionMatrixAdminOnly",
  system_admin_matrix_fixed: "systemAdminMatrixFixed",
  role_exceeds_actor_permissions: "roleExceedsActorPermissions",
  user_exceeds_actor_permissions: "userExceedsActorPermissions",
  role_name_conflict: "roleNameConflict",
  inactive_role_read_only: "roleInactiveReadOnly",
  system_role_protected: "systemRoleProtected",
  external_group_already_mapped: "externalGroupAlreadyMapped",
  system_prompt_exists: "systemPromptExists",
  document_reference_duplicate: "documentReferenceDuplicate",
  approval_already_in_progress: "approvalAlreadyInProgress",
  validation_retry_limit_reached: "validationRetryLimitReached",
  // CHG-514: project role template errors.
  project_role_template_builtin: "projectRoleTemplateBuiltinError",
  project_role_template_in_use: "projectRoleTemplateInUseError",
  project_role_template_inactive: "projectRoleTemplateInactiveError",
  project_role_template_name_conflict: "projectRoleTemplateNameConflict",
  project_role_template_operations_required: "projectRoleTemplateOperationsRequired",
  project_chat_test_required: "projectChatTestRequired",
  project_graph_view_required: "projectGraphViewRequired",
  project_name_required: "projectsNameRequired",
  project_not_found: "apiNotFound",
  project_owner_required: "apiForbidden",
  stale_project_version: "apiConflict",
  validation_error: "apiValidation",
  validation_execution_configuration_changed: "validationExecutionConfigurationChanged",
};

function asApiError(error: unknown): ApiError | null {
  if (!(error instanceof Error)) return null;
  const candidate = error as Partial<ApiError>;
  return typeof candidate.status === "number" && typeof candidate.code === "string" ? error as ApiError : null;
}

function statusTranslationKey(status: number): TranslationKey {
  if (status === 401) return "apiUnauthorized";
  if (status === 403) return "apiForbidden";
  if (status === 404) return "apiNotFound";
  if (status === 409) return "apiConflict";
  if (status === 422) return "apiValidation";
  if (status >= 500) return "apiServiceUnavailable";
  return "apiGenericError";
}

function withRequestId(message: string, requestId: string | undefined, format: Format): string {
  return requestId && /^[A-Za-z0-9_-]{1,80}$/.test(requestId) ? format("apiErrorWithRequestId", { message, requestId }) : message;
}

export function operationalErrorMessage(
  error: unknown,
  t: Translate,
  format: Format,
  fallbackKey: TranslationKey = "apiGenericError",
): string {
  const apiError = asApiError(error);
  if (error instanceof UiValidationError) return t(error.key);
  if (!apiError) return t(error instanceof MutationOutcomeUnknown ? "feedbackResultUnknown" : error instanceof TransportError ? "apiNetworkError" : error instanceof Error && error.name === "AbortError" ? "apiRequestCancelled" : error instanceof Error && error.name === "TimeoutError" ? "feedbackResultUnknown" : fallbackKey);
  const key = codeTranslationKeys[apiError.code] ?? (apiError.code === "api_error" ? fallbackKey : statusTranslationKey(apiError.status));
  return withRequestId(t(key) + affectedNames(apiError, format), apiError.requestId, format);
}

/** CHG-511 MDEP511-003: the projects or documents a refusal names, so the user knows what to change first. */
function affectedNames(error: ApiError, format: Format): string {
  const details = (error.details ?? {}) as { dependencies?: { projects?: { name?: string }[] }[]; documents?: { title?: string | null }[]; project_name?: string | null };
  const names = [
    ...(details.dependencies ?? []).flatMap((dependency) => (dependency.projects ?? []).map((project) => project.name)),
    ...(details.documents ?? []).map((document) => document.title),
    ...(details.project_name ? [details.project_name] : []),
  ].filter((name): name is string => Boolean(name));
  const unique = Array.from(new Set(names));
  return unique.length ? format("errorAffectedNames", { names: unique.slice(0, 10).join(format("listSeparator", {})) + (unique.length > 10 ? "…" : "") }) : "";
}

export function operationalCodeMessage(
  code: string | null | undefined,
  t: Translate,
  format: Format,
  fallbackKey: TranslationKey = "apiGenericError",
  requestId?: string,
): string {
  const key = code ? codeTranslationKeys[code] ?? fallbackKey : fallbackKey;
  return withRequestId(t(key), requestId, format);
}
