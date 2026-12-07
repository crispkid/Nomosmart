import type { Locale } from "@/lib/i18n";
import { formatDateMinute } from "@/lib/dateFormat";


type ReportCellValue = string | number | boolean | null | undefined;

const ratioFields = new Set([
  "cited_answer_rate",
  "error_rate",
  "failure_rate",
  "human_correct_rate",
  "needs_revision_rate",
  "no_answer_rate",
  "pass_rate",
  "success_rate",
  "validation_pass_rate"
]);

const ISO_DATE_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

const moneyFields = new Set(["provider_reported_cost", "estimated_cost"]);
const latencyFields = new Set(["avg_latency_ms", "p95_latency_ms"]);

export function formatReportCell(
  key: string,
  value: ReportCellValue,
  locale: Locale,
  officialCostNotProvided: string,
  metricKey?: string | null,
) {
  if (value === null || value === undefined) {
    return key === "provider_reported_cost" ? officialCostNotProvided : "—";
  }
  // UIFIX541-006: date-times are shown in the user's locale and time zone (CSV and API keep ISO).
  if (typeof value === "string" && ISO_DATE_TIME.test(value)) return formatDateMinute(value, locale, value);
  if (typeof value !== "number") return value;
  if (!Number.isFinite(value)) return "—";

  const language = locale === "en" ? "en-US" : "zh-TW";
  // UIFIX541-005: a generic metric_value is a ratio when its row's metric_key is one.
  if (ratioFields.has(key) || (key === "metric_value" && metricKey && ratioFields.has(metricKey))) {
    return new Intl.NumberFormat(language, {
      style: "percent",
      maximumFractionDigits: 2,
    }).format(value);
  }
  if (moneyFields.has(key)) {
    return new Intl.NumberFormat(language, {
      maximumFractionDigits: 8,
      useGrouping: true,
    }).format(value);
  }
  if (latencyFields.has(key)) {
    return new Intl.NumberFormat(language, {
      maximumFractionDigits: 2,
      useGrouping: true,
    }).format(value);
  }
  return new Intl.NumberFormat(language, {
    maximumFractionDigits: 5,
    useGrouping: true,
  }).format(value);
}
