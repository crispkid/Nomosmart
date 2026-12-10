/** The API base path: from the runtime configuration in the browser, from the environment on the server. */
export function apiBaseUrl(): string {
  const configured = typeof window !== "undefined" && window.__NOMOSMART_RUNTIME_CONFIG__
    ? window.__NOMOSMART_RUNTIME_CONFIG__.apiBaseUrl
    : process.env.FRONTEND_PUBLIC_API_BASE_URL ?? "/api/backend";
  return configured.replace(/\/$/, "");
}

export function safeReturnPath(value: string | null | undefined): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.includes("\\")) return "/";
  try {
    const parsed = new URL(value, "http://nomosmart.local");
    if (parsed.origin !== "http://nomosmart.local") return "/";
    const path = parsed.pathname;
    const knownRoute = path === "/" || path === "/projects" || path.startsWith("/project/") || path === "/approve" || path.startsWith("/approve/") || path === "/reports" || path === "/system" || path === "/api-docs";
    if (!knownRoute || path === "/login" || path.startsWith("/auth/callback") || path.startsWith("/api/auth/")) return "/";
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return "/";
  }
}
