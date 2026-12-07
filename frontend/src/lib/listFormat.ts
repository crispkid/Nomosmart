/** CHG-538 TEXT538-002: names joined with the list separator of the application locale. */
type AppLocale = "en" | "zh";

const separators: Record<AppLocale, string> = { zh: "、", en: ", " };

export function formatList(items: readonly string[], locale: AppLocale): string {
  return items.join(separators[locale]);
}
