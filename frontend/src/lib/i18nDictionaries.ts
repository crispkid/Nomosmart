// I18NSPLIT538-001: each locale dictionary is its own lazily loaded chunk. A page loads the active
// locale only; the other one is loaded when the user switches language (or when a message must be
// re-resolved from the other language, see `useI18n().localize`).
import { hasDictionary, registerDictionary, type Locale, type TranslationDictionary } from "@/lib/i18n";

const loaders: Record<Locale, () => Promise<{ default: TranslationDictionary }>> = {
  zh: () => import("@/i18n/locales/zh.json"),
  en: () => import("@/i18n/locales/en.json"),
};

// React's `use()` reads `status` on a promise it has seen: a fulfilled one returns at once instead of
// suspending, so a component may call `use(loadDictionary(locale))` on every render.
type TrackedPromise = Promise<void> & { status?: "pending" | "fulfilled" | "rejected"; value?: void; reason?: unknown };

const pending = new Map<Locale, TrackedPromise>();
const resolved: TrackedPromise = Object.assign(Promise.resolve(), { status: "fulfilled" as const, value: undefined });

/** Loads and registers one locale dictionary; repeated calls share the same request. */
export function loadDictionary(locale: Locale): Promise<void> {
  if (hasDictionary(locale)) return resolved;
  let request = pending.get(locale);
  if (!request) {
    const tracked: TrackedPromise = loaders[locale]().then((module) => { registerDictionary(locale, module.default); });
    tracked.status = "pending";
    // A failed chunk request (offline, redeploy) may be retried by the next caller.
    tracked.then(() => { tracked.status = "fulfilled"; tracked.value = undefined; }, (reason) => { tracked.status = "rejected"; tracked.reason = reason; pending.delete(locale); });
    pending.set(locale, tracked);
    request = tracked;
  }
  return request;
}
