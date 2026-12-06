"use client";

import { use, useEffect, useRef, type ReactNode } from "react";
import { hasDictionary } from "@/lib/i18n";
import { initializeLocale, LocaleSnapshotContext, type Locale } from "@/lib/i18nClient";
import { loadDictionary } from "@/lib/i18nDictionaries";

/**
 * I18NSPLIT538-001: renders its children only once the active locale's dictionary is registered. The
 * server waits for it before sending the page and hydration keeps the server HTML while the browser
 * loads the same dictionary chunk, so no untranslated key is ever shown.
 */
export function useLoadedDictionary(locale: Locale) {
  if (!hasDictionary(locale)) use(loadDictionary(locale));
}

export function LocaleProvider({ initialLocale, children }: { initialLocale: Locale; children: ReactNode }) {
  useLoadedDictionary(initialLocale);
  const initialized = useRef(false);
  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    initializeLocale();
  }, []);
  return <LocaleSnapshotContext.Provider value={initialLocale}>{children}</LocaleSnapshotContext.Provider>;
}
