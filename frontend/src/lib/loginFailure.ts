import type { TranslationKey } from "@/lib/i18nClient";

/** LOGINMSG553-003..005: why a submitted sign-in failed; each kind has its own message. */
export type LoginFailure = "credentials" | "service" | "rate_limited" | "account_unavailable";

export const loginFailureKeys: Record<LoginFailure, TranslationKey> = {
  credentials: "protocolLoginFailed", service: "loginServiceTemporarilyUnavailable", rate_limited: "loginTooManyAttempts",
  account_unavailable: "loginNoticeAccountUnavailable",
};

/** CHG-567 ACCTEND567-005: the backend sends these only after the password was verified. */
const ACCOUNT_UNAVAILABLE_CODES = new Set(["user_disabled", "user_not_synchronized"]);

/**
 * Classifies a non-2xx sign-in response. 429 is the attempt limit; 5xx and 409 (the sign-in mode changed since the page
 * loaded) are the service; a 403 for a disabled or unsynchronized account says so (CHG-567); 401, other 403s and any
 * other refusal keep the credential message, which also points to the administrator. A network error never reaches
 * here: the caller treats it as the service.
 */
export function loginFailureFor(status: number, code?: unknown): LoginFailure {
  if (status === 429) return "rate_limited";
  if (status === 403 && typeof code === "string" && ACCOUNT_UNAVAILABLE_CODES.has(code)) return "account_unavailable";
  if (status === 409 || status >= 500) return "service";
  return "credentials";
}
