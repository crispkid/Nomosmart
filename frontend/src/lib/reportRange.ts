/** CHG-608 REPORTRANGE608-001/002: the longest range a system-scope report accepts. */
export const SYSTEM_MAX_RANGE_DAYS = 366;

/** Days between two `YYYY-MM-DD` dates. */
export function rangeDays(dateFrom: string, dateTo: string): number {
  return (Date.parse(`${dateTo}T00:00:00Z`) - Date.parse(`${dateFrom}T00:00:00Z`)) / 86_400_000;
}

/** The message key for a report range the page must not send, or null when it may be sent. */
export function reportRangeError(scope: string, dateFrom: string, dateTo: string): "reportInvalidDateRange" | "reportRangeTooLong" | null {
  if (!dateFrom || !dateTo || dateFrom > dateTo) return "reportInvalidDateRange";
  if (scope === "system" && rangeDays(dateFrom, dateTo) > SYSTEM_MAX_RANGE_DAYS) return "reportRangeTooLong";
  return null;
}
