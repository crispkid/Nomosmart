/**
 * Login-page notices.
 *
 * A notice arrives either as the `notice` query parameter or in the `nomosmart_login_notice` cookie,
 * which the backend sets when an OIDC sign-in fails. The cookie is HttpOnly, so only the server-side
 * login page reads it.
 */
export const AUTH_COOKIES = {
  loginNotice: "nomosmart_login_notice"
} as const;

export type LoginNotice = "session_expired" | "logged_out" | "logout_incomplete" | "account_unavailable" | "auth_service_unavailable" | "oidc_error";

const loginNotices = new Set<LoginNotice>(["session_expired", "logged_out", "logout_incomplete", "account_unavailable", "auth_service_unavailable", "oidc_error"]);

export function parseLoginNotice(value: string | null | undefined): LoginNotice | null {
  return value && loginNotices.has(value as LoginNotice) ? value as LoginNotice : null;
}
