"use client";

import { use, useEffect, useRef, type ReactNode } from "react";
import { initializeLocale, LocaleSnapshotContext, type Locale } from "@/lib/i18nClient";
import { loadDictionary } from "@/lib/i18nDictionaries";

/**
 * I18NSPLIT538-001: renders its children only once the active locale's dictionary is registered. The
 * server waits for it before sending the page and hydration keeps the server HTML while the browser
 * loads the same dictionary chunk, so no untranslated key is ever shown.
 *
 * `use()` is called on every render (a loaded dictionary returns a fulfilled promise, which does not
 * suspend) and the waiting happens in a component with no other hooks, so the hook order never changes
 * between the suspended and the resumed render (React error 467).
 */
export function useLoadedDictionary(locale: Locale) {
  use(loadDictionary(locale));
}

function DictionaryGate({ locale, children }: { locale: Locale; children: ReactNode }) {
  useLoadedDictionary(locale);
  return children;
}

export function LocaleProvider({ initialLocale, children }: { initialLocale: Locale; children: ReactNode }) {
  const initialized = useRef(false);
  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    initializeLocale();
  }, []);
  return <LocaleSnapshotContext.Provider value={initialLocale}><DictionaryGate locale={initialLocale}>{children}</DictionaryGate></LocaleSnapshotContext.Provider>;
}
