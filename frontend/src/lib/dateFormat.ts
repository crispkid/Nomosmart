/** Dates always follow the application locale, never the browser default (OPT424-034). */
type AppLocale = "en" | "zh";

function localeTag(locale: AppLocale): string {
  return locale === "en" ? "en-US" : "zh-TW";
}

export function formatShortDateTime(value: string | null | undefined, locale: AppLocale, empty = ""): string {
  if (!value) return empty;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(localeTag(locale), { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

/** CHG-495 M19: month and day only (station confirmation dates). */
export function formatShortDate(value: string | null | undefined, locale: AppLocale, empty = ""): string {
  if (!value) return empty;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleDateString(localeTag(locale), { month: "2-digit", day: "2-digit" });
}

export function formatTime(value: string | number | null | undefined, locale: AppLocale, empty = ""): string {
  if (value === null || value === undefined || value === "") return empty;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleTimeString(localeTag(locale), { hour: "2-digit", minute: "2-digit" });
}

export function formatDateTime(value: string | null | undefined, locale: AppLocale, empty = ""): string {
  if (!value) return empty;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(localeTag(locale));
}

/**
 * CHG-538 TEXT538-001: year, month, day, hour and minute in the user's time zone and the application locale; replaces
 * cutting the API's UTC string (`2026-12-07T01:30` shown as local time).
 */
export function formatDateMinute(value: string | number | null | undefined, locale: AppLocale, empty = ""): string {
  if (!value) return empty;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString(localeTag(locale), { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

/**
 * CHG-607: the publication range of a graph document group, in the user's time zone. Ranges within one day show the
 * hours, so groups of a busy day stay distinguishable.
 */
export function formatDateRange(first: string | null | undefined, last: string | null | undefined, locale: AppLocale, empty = ""): string {
  if (!first || !last) return empty;
  const start = new Date(first);
  const end = new Date(last);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return empty;
  const day = { year: "numeric", month: "2-digit", day: "2-digit" } as const;
  const startDay = start.toLocaleDateString(localeTag(locale), day);
  const endDay = end.toLocaleDateString(localeTag(locale), day);
  if (startDay !== endDay) return `${startDay} – ${endDay}`;
  const time = { hour: "2-digit", minute: "2-digit" } as const;
  return `${startDay} ${start.toLocaleTimeString(localeTag(locale), time)} – ${end.toLocaleTimeString(localeTag(locale), time)}`;
}
