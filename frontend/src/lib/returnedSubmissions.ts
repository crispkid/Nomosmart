import { listMyApprovalSubmissionsPage, type ApiFetch, type ApprovalRequestResponse } from "@/lib/api";

/**
 * CHG-496 HOME496-001: returned submissions that still need the submitter. A returned request stays
 * `rejected` after the document is revised and submitted again, so a returned submission is open only
 * while it is still the newest submission of its document (D496-04, option C). CHG-535 PERF535-002: the
 * backend applies that rule (`latest_only`), so one request reads the list.
 */
export async function readOpenReturnedSubmissions(apiFetch: ApiFetch, limit: number, signal?: AbortSignal): Promise<ApprovalRequestResponse[]> {
  const page = await listMyApprovalSubmissionsPage(apiFetch, null, { result: "rejected", latest_only: "true" }, signal);
  return page.items.slice(0, limit);
}
