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
  // CHG-467 REVROUTE467-010/011
  "review.reassigned": ["notificationReviewReassignedTitle", "notificationReviewReassignedMessage"],
  "review.returned_by_administration": ["notificationReviewReturnedByAdministrationTitle", "notificationReviewReturnedByAdministrationMessage"],
  "document.published": ["notificationDocumentPublishedTitle", "notificationDocumentPublishedMessage"],
  "document.active_switched": ["notificationDocumentActiveSwitchedTitle", "notificationDocumentActiveSwitchedMessage"],
  reference_source_event: ["notificationReferenceTitle", "notificationReferenceMessage"],
  "graph_sync.failed": ["notificationGraphTitle", "notificationGraphMessage"],
};
