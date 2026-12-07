import type { Locale, TranslationKey } from "@/lib/i18n";
import { formatPersonName } from "@/lib/personName";

type Translate = (key: TranslationKey) => string;

type NamedApprovalItem = { document_title?: string | null; project_name?: string | null; version_label?: string | null };

export type SubmitterDisplay = {
  submitter_given_name: string | null;
  submitter_family_name: string | null;
  submitter_name: string | null;
  submitter_email: string | null;
  submitter_id: string | null;
};

/** UIFIX542-002: list rows name the document, project and version; a missing value reads "not available", never an ID prefix. */
export function approvalItemNames(item: NamedApprovalItem, t: Translate) {
  return {
    document: item.document_title?.trim() || t("approvalDocumentUnavailable"),
    project: item.project_name?.trim() || t("approvalProjectUnavailable"),
    version: item.version_label?.trim() || t("approvalVersionUnavailable"),
  };
}

/** UIFIX542-002: the submitter's name, else e-mail, else a readable "not available". */
export function approvalSubmitterName(item: SubmitterDisplay, locale: Locale, t: Translate) {
  return formatPersonName({
    given_name: item.submitter_given_name,
    family_name: item.submitter_family_name,
    display_name: item.submitter_name
  }, locale) || item.submitter_email || t(item.submitter_id ? "approvalPersonUnavailable" : "approvalSubmitterUnknown");
}

/** The hover detail for the submitter: the e-mail when known. */
export function approvalSubmitterDetail(item: SubmitterDisplay, t: Translate) {
  if (item.submitter_name && item.submitter_email) return item.submitter_email;
  if (!item.submitter_id) return t("approvalSubmitterUnknown");
  return item.submitter_email ?? t("approvalPersonUnavailable");
}
