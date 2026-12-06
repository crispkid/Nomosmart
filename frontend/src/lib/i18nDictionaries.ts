// I18NSPLIT538-001: each locale dictionary is its own lazily loaded chunk. A page loads the active
// locale only; the other one is loaded when the user switches language (or when a message must be
// re-resolved from the other language, see `useI18n().localize`).
import { hasDictionary, registerDictionary, type Locale, type TranslationDictionary } from "@/lib/i18n";

const loaders: Record<Locale, () => Promise<{ default: TranslationDictionary }>> = {
  zh: () => import("@/i18n/locales/zh.json"),
  en: () => import("@/i18n/locales/en.json"),
};

const pending = new Map<Locale, Promise<void>>();
const resolved: Promise<void> = Promise.resolve();

/** Loads and registers one locale dictionary; repeated calls share the same request. */
export function loadDictionary(locale: Locale): Promise<void> {
  if (hasDictionary(locale)) return resolved;
  let request = pending.get(locale);
  if (!request) {
    request = loaders[locale]().then((module) => { registerDictionary(locale, module.default); });
    // A failed chunk request (offline, redeploy) may be retried by the next caller.
    request.catch(() => { pending.delete(locale); });
    pending.set(locale, request);
  }
  return request;
}
