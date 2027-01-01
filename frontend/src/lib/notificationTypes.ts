import type { TranslationKey } from "@/lib/i18n";

/** Title and message keys per notification type; shared by the notification centre and the report alerts (UIFIX541-003). */
export const notificationCopies: Record<string, [TranslationKey, TranslationKey]> = {
  "auth.directory.sync_failed": ["authDirectorySyncFailedTitle", "authDirectorySyncFailedHelp"],
  "auth.emergency.enabled": ["authEmergencyAlertTitle", "authEmergencyAlert_enabled"],
  "auth.emergency.disabled": ["authEmergencyAlertTitle", "authEmergencyAlert_disabled"],
  "auth.emergency.login": ["authEmergencyAlertTitle", "authEmergencyAlert_login"],
  "auth.emergency.reauth": ["authEmergencyAlertTitle", "authEmergencyAlert_reauth"],
  "auth.emergency.restored": ["authEmergencyAlertTitle", "authEmergencyAlert_restored"],
  "auth.emergency.rotated": ["authEmergencyAlertTitle", "authEmergencyAlert_rotated"],
  "review.manager.pending": ["notificationReviewManagerPendingTitle", "notificationReviewManagerPendingMessage"],
  "review.owner.pending": ["notificationReviewOwnerPendingTitle", "notificationReviewOwnerPendingMessage"],
  "review.approved": ["notificationReviewApprovedTitle", "notificationReviewApprovedMessage"],
  "review.rejected": ["notificationReviewRejectedTitle", "notificationReviewRejectedMessage"],
  // CHG-467 REVROUTE467-010/011: a review reassigned or returned by approval administration.
  "review.reassigned": ["notificationReviewReassignedTitle", "notificationReviewReassignedMessage"],
  "review.returned_by_administration": ["notificationReviewReturnedByAdministrationTitle", "notificationReviewReturnedByAdministrationMessage"],
  "document.published": ["notificationDocumentPublishedTitle", "notificationDocumentPublishedMessage"],
  "document.active_switched": ["notificationDocumentActiveSwitchedTitle", "notificationDocumentActiveSwitchedMessage"],
  reference_source_event: ["notificationReferenceTitle", "notificationReferenceMessage"],
  "graph_sync.failed": ["notificationGraphTitle", "notificationGraphMessage"],
};

const NAMED_VERSION_TYPES = new Set(["review.manager.pending", "review.owner.pending", "review.approved", "review.rejected", "review.reassigned", "review.returned_by_administration", "document.published", "document.active_switched"]);

/**
 * UIFIX542-003: review and publish notifications name the document and its version label from the payload.
 * Notifications written before the payload carried them read as "a document version", never an ID prefix.
 */
export function notificationMessage(
  type: string,
  payload: Record<string, unknown>,
  t: (key: TranslationKey) => string,
  format: (key: TranslationKey, params: Record<string, string | number>) => string,
): string {
  const keys = notificationCopies[type];
  if (!keys) return t("notificationGenericMessage");
  if (!NAMED_VERSION_TYPES.has(type)) return t(keys[1]);
  const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
  const document = text(payload.document_title), version = text(payload.version_label);
  return document && version ? format(keys[1], { document, version }) : t(`${keys[1]}Unnamed` as TranslationKey);
}
