import type { TranslationKey } from "@/lib/i18nClient";

/** LOGINMSG553-003..005: why a submitted sign-in failed; each kind has its own message. */
export type LoginFailure = "credentials" | "service" | "rate_limited";

export const loginFailureKeys: Record<LoginFailure, TranslationKey> = {
  credentials: "protocolLoginFailed", service: "loginServiceTemporarilyUnavailable", rate_limited: "loginTooManyAttempts",
};

/**
 * Classifies a non-2xx sign-in response. 429 is the attempt limit; 5xx and 409 (the sign-in mode changed since the page
 * loaded) are the service; 401, 403 and any other refusal keep the credential message, which also points to the
 * administrator. A network error never reaches here: the caller treats it as the service.
 */
export function loginFailureFor(status: number): LoginFailure {
  if (status === 429) return "rate_limited";
  if (status === 409 || status >= 500) return "service";
  return "credentials";
}
