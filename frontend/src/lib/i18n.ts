// I18NSPLIT538-001: the locale dictionaries are not imported here. Each page loads only the active
// locale's dictionary (`i18nDictionaries.ts`) and registers it before anything is rendered with it.
import type zhDictionary from "@/i18n/locales/zh.json";

export type TranslationKey = keyof typeof zhDictionary;
export type TranslationDictionary = Record<TranslationKey, string>;

export type Locale = "en" | "zh";
export const localePreferenceKey = "nomosmart_locale";

export const supportedLocales: Array<{ code: Locale; htmlLang: string; label: string }> = [
  { code: "zh", htmlLang: "zh-Hant", label: "繁體中文" },
  { code: "en", htmlLang: "en", label: "English" }
];

const dictionaries: Partial<Record<Locale, TranslationDictionary>> = {};
const dictionaryListeners = new Set<() => void>();
let dictionaryRevision = 0;

export function isSupportedLocale(value: string | null): value is Locale {
  return supportedLocales.some((item) => item.code === value);
}

export function htmlLangForLocale(value: Locale) {
  return supportedLocales.find((item) => item.code === value)?.htmlLang ?? "zh-Hant";
}

/** Makes a loaded dictionary available to `t` and the message reverse lookup. */
export function registerDictionary(locale: Locale, dictionary: TranslationDictionary) {
  if (dictionaries[locale] === dictionary) return;
  dictionaries[locale] = dictionary;
  dictionaryRevision += 1;
  reverseTables = null;
  for (const listener of dictionaryListeners) listener();
}

export function hasDictionary(locale: Locale) {
  return Boolean(dictionaries[locale]);
}

/** Changes whenever a dictionary is registered, so readers of `localizeKnownMessage` can re-render. */
export function getDictionaryRevision() {
  return dictionaryRevision;
}

export function subscribeDictionaries(listener: () => void) {
  dictionaryListeners.add(listener);
  return () => { dictionaryListeners.delete(listener); };
}

export function t(key: TranslationKey, locale: Locale = "zh") {
  return dictionaries[locale]?.[key] ?? dictionaries.zh?.[key] ?? key;
}

/** UIFIX541-011: a message with a `<key>One` variant uses it when `count` is 1 (English singular). */
function pluralKey(key: TranslationKey, params: Record<string, string | number>, locale: Locale): TranslationKey {
  if (String(params.count) !== "1") return key; // a count already formatted for display is still singular
  const one = `${key}One` as TranslationKey;
  return (dictionaries[locale] ?? dictionaries.zh)?.[one] !== undefined ? one : key;
}

export function formatTranslation(key: TranslationKey, params: Record<string, string | number>, locale: Locale = "zh") {
  return Object.entries(params).reduce((message, [paramKey, value]) => message.replaceAll(`{${paramKey}}`, String(value)), t(pluralKey(key, params, locale), locale));
}

function escapeRegularExpression(value: string) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

type CompiledTemplate = { key: TranslationKey; pattern: RegExp; names: string[] };

function compileTemplate(key: TranslationKey, template: string): CompiledTemplate | null {
  const names: string[] = [];
  const pieces = template.split(/(\{[A-Za-z0-9_]+\})/g);
  const pattern = pieces.map((piece) => {
    const match = piece.match(/^\{([A-Za-z0-9_]+)\}$/);
    if (!match) return escapeRegularExpression(piece);
    names.push(match[1]);
    return "(.+?)";
  }).join("");
  // A template that is only placeholders (e.g. "{count}") matches any text and would rewrite unrelated messages (CHG-511 D511-17).
  if (!names.length || !pieces.some((piece, index) => index % 2 === 0 && piece.trim())) return null;
  return { key, pattern: new RegExp(`^${pattern}$`, "s"), names };
}

// I18NPERF538-001: built once per set of loaded dictionaries instead of scanning every key on each call.
// Order matches the original scan: keys in dictionary order, the zh text before the en text of each key.
type ReverseTables = { exact: Map<string, TranslationKey>; templates: CompiledTemplate[] };
let reverseTables: ReverseTables | null = null;

function buildReverseTables(): ReverseTables {
  const exact = new Map<string, TranslationKey>();
  const templates: CompiledTemplate[] = [];
  const order = dictionaries.zh ?? dictionaries.en;
  if (!order) return { exact, templates };
  for (const key of Object.keys(order) as TranslationKey[]) {
    for (const sourceLocale of ["zh", "en"] as const) {
      const text = dictionaries[sourceLocale]?.[key];
      if (text === undefined) continue;
      if (!exact.has(text)) exact.set(text, key);
      const compiled = compileTemplate(key, text);
      if (compiled) templates.push(compiled);
    }
  }
  return { exact, templates };
}

function localizeKnownMessageAtDepth(message: string, locale: Locale, depth: number): string | null {
  const tables = reverseTables ??= buildReverseTables();
  const key = tables.exact.get(message);
  if (key !== undefined) return t(key, locale);
  if (depth >= 4) return null;
  for (const template of tables.templates) {
    const match = message.match(template.pattern);
    if (!match) continue;
    const localizedParams = Object.fromEntries(template.names.map((name, index) => {
      const value = match[index + 1];
      return [name, localizeKnownMessageAtDepth(value, locale, depth + 1) ?? value];
    }));
    return formatTranslation(template.key, localizedParams, locale);
  }
  return null;
}

/** Re-resolve a previously formatted known UI message after a live locale switch. */
export function localizeKnownMessageOrNull(message: string, locale: Locale): string | null {
  return localizeKnownMessageAtDepth(message, locale, 0);
}

export function localizeKnownMessage(message: string, locale: Locale): string {
  return localizeKnownMessageOrNull(message, locale) ?? message;
}

/** Every supported locale has its dictionary loaded (the reverse lookup then covers both languages). */
export function allDictionariesLoaded() {
  return supportedLocales.every((item) => Boolean(dictionaries[item.code]));
}
