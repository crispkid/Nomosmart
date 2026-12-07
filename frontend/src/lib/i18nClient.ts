"use client";

import { createContext, useCallback, useContext, useSyncExternalStore } from "react";
import { allDictionariesLoaded, formatTranslation, getDictionaryRevision, hasDictionary, htmlLangForLocale, isSupportedLocale, localePreferenceKey, localizeKnownMessageOrNull, subscribeDictionaries, supportedLocales as locales, t as translate, type Locale, type TranslationKey } from "@/lib/i18n";
import { loadDictionary } from "@/lib/i18nDictionaries";

export { htmlLangForLocale, isSupportedLocale, supportedLocales, type Locale, type TranslationKey } from "@/lib/i18n";

export const localeStorageKey = localePreferenceKey;
export const LocaleSnapshotContext = createContext<Locale>("zh");

const localeListeners = new Set<() => void>();
let activeLocale: Locale | null = null;

function localeFromDocument(): Locale {
  if (typeof document === "undefined") return "zh";
  return document.documentElement.lang.toLowerCase().startsWith("en") ? "en" : "zh";
}

export function readStoredLocale(): Locale {
  if (typeof window === "undefined") return "zh";
  try {
    const savedLocale = window.localStorage.getItem(localeStorageKey);
    if (isSupportedLocale(savedLocale)) return savedLocale;
  } catch { /* Preference storage is optional; authentication must remain usable. */ }
  return localeFromDocument();
}

function emitLocaleChange() {
  for (const listener of localeListeners) listener();
}

function getCurrentLocale() {
  return activeLocale ?? localeFromDocument();
}

let requestedLocale: Locale | null = null;

/**
 * I18NSPLIT538-001: a locale becomes active only once its dictionary is loaded, so the page never shows
 * untranslated keys; until then the current language stays on screen. The latest request wins.
 */
export function setLocalePreference(nextLocale: Locale, persist = true): void {
  if (typeof window === "undefined" || !isSupportedLocale(nextLocale)) return;
  requestedLocale = nextLocale;
  if (hasDictionary(nextLocale)) { applyLocalePreference(nextLocale, persist); return; }
  void loadDictionary(nextLocale).then(() => {
    if (requestedLocale === nextLocale) applyLocalePreference(nextLocale, persist);
  }, () => { /* The chunk failed to load: keep the current language; the next switch retries. */ });
}

function applyLocalePreference(nextLocale: Locale, persist: boolean) {
  const changed = getCurrentLocale() !== nextLocale;
  activeLocale = nextLocale;
  document.documentElement.lang = htmlLangForLocale(nextLocale);
  if (persist) {
    try { window.localStorage.setItem(localeStorageKey, nextLocale); }
    catch { /* Keep the in-memory preference when persistence is unavailable. */ }
  }
  try {
    document.cookie = `${localePreferenceKey}=${nextLocale}; Path=/; Max-Age=31536000; SameSite=Lax${window.location.protocol === "https:" ? "; Secure" : ""}`;
  } catch { /* A blocked preference cookie must not break login. */ }
  if (changed) emitLocaleChange();
}

export function initializeLocale() {
  if (typeof window === "undefined") return "zh";
  const nextLocale = readStoredLocale();
  setLocalePreference(nextLocale, false);
  return nextLocale;
}

function subscribeLocale(listener: () => void) {
  localeListeners.add(listener);
  return () => localeListeners.delete(listener);
}

/** Loads the dictionaries not yet loaded, so a message from the other language can be re-resolved. */
function loadMissingDictionaries(message: string) {
  if (allDictionariesLoaded() || !/[\p{L}]/u.test(message)) return;
  for (const item of locales) if (!hasDictionary(item.code)) void loadDictionary(item.code).catch(() => undefined);
}

export function useI18n() {
  const initialLocale = useContext(LocaleSnapshotContext);
  const serverSnapshot = useCallback(() => initialLocale, [initialLocale]);
  const locale = useSyncExternalStore(subscribeLocale, getCurrentLocale, serverSnapshot);
  // A dictionary registered later (the other language) re-renders readers of `localize`.
  const dictionaryRevision = useSyncExternalStore(subscribeDictionaries, getDictionaryRevision, getDictionaryRevision);
  const t = useCallback(
    (key: TranslationKey, requestedLocale: Locale = locale) => translate(key, requestedLocale),
    [locale],
  );
  const format = useCallback(
    (key: TranslationKey, params: Record<string, string | number>) => formatTranslation(key, params, locale),
    [locale],
  );
  const localizeKnown = useCallback((message: string) => {
    const localized = localizeKnownMessageOrNull(message, locale);
    if (localized === null) loadMissingDictionaries(message);
    return localized;
  // eslint-disable-next-line react-hooks/exhaustive-deps -- the revision invalidates the lookup when a dictionary arrives.
  }, [locale, dictionaryRevision]);
  const localize = useCallback((message: string) => localizeKnown(message) ?? message, [localizeKnown]);
  return {
    locale,
    setLocale: setLocalePreference,
    t,
    format,
    localize,
    localizeKnown,
  };
}
