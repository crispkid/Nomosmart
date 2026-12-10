import { redirect } from "next/navigation";

/**
 * Earlier sign-in callback URL. Sign-in now completes on the backend
 * (`/api/backend/auth/oidc/callback`), so a request that still arrives here, such as a bookmark or a
 * late identity-provider redirect, is sent back to the login page with the sign-in failure notice.
 */
export default function LegacyOidcCallbackPage() {
  redirect("/login?notice=oidc_error");
}
