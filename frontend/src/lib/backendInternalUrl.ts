/** CHG-535 AUTHFIX535-006: the one rule for where the frontend server reaches the backend API.
 *  Deployments set BACKEND_INTERNAL_API_BASE_URL; local development falls back to the default backend port.
 *  The browser-facing base URL is never used here, because it is a relative path the server cannot fetch. */
export function backendInternalApiBaseUrl(): string {
  return (process.env.BACKEND_INTERNAL_API_BASE_URL || "http://127.0.0.1:8000/api/v1").replace(/\/$/, "");
}
