"use client";

import { Modal } from "@/components/Modal";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { BrowserTitle } from "@/lib/browserTitle";
import { transportFetch } from "@/lib/transportError";
import { FeedbackProvider } from "./FeedbackProvider";
import { GraphLayoutSession } from "./GraphLayoutSession";
import { clearGraphLayoutSession } from "@/lib/graphLayoutCache";
import { createOperationGuardRegistry, type OperationGuardRegistry } from "@/lib/operationGuard";
import { ApplicationAccessDenied } from "./ApplicationAccessDenied";
import { AuthConnectionRecovery } from "./AuthConnectionRecovery";
import { apiJson, can, canAnyView, discardSessionDraft, restoreSessionDraft, type CurrentUser, type PermissionAction } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";
import { apiBaseUrl, safeReturnPath } from "@/lib/oidc";
import { captureSessionDraft, randomDraftNonce } from "@/lib/sessionDrafts";
import { formatPersonName } from "@/lib/personName";
import { isProtectedApplicationPage } from "@/lib/applicationRoutes";

type SessionState = { authenticated: boolean; csrf_token: string | null; idle_expires_at: string | null; reason?: "account_unavailable" | null };
type DraftPointer = { draftId: string; nonce: string; returnPath: string };
type AuthValue = {
  /** @deprecated Token installation is retired; callers must sign in through the server. */
  tokens: null;
  installTokens: (_retired: unknown) => never;
  currentUser: CurrentUser | null;
  applicationAccess: "checking" | "granted" | "denied";
  authReady: boolean;
  authError: string | null;
  userDisplayName: string;
  apiFetch: (input: string, init?: RequestInit) => Promise<Response>;
  logout: () => Promise<void>;
  can: (moduleName: string, functionName: string, action: PermissionAction) => boolean;
  canViewModule: (moduleName: string) => boolean;
  operationGuards: OperationGuardRegistry;
};
const AuthContext = createContext<AuthValue | null>(null);
function rejectRetiredTokens(_retired: unknown): never { throw new Error("auth_contract_changed: use server sign-in"); }
const draftStorage = "nomosmart-session-draft-pointer";

export function AuthProvider({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { locale, t } = useI18n();
  const [currentUser, setCurrentUser] = useState<CurrentUser | null>(null);
  const [applicationAccess, setApplicationAccess] = useState<AuthValue["applicationAccess"]>("checking");
  const [authReady, setAuthReady] = useState(false);
  // CHG-576 AUTHPROBE576-001: the failure is kept as a flag and worded at render time, so the probe does not
  // depend on the translation function and switching the language never repeats it.
  const [authFailed, setAuthFailed] = useState(false);
  const authError = authFailed ? t("authLoadFailed") : null;
  const [deadline, setDeadline] = useState<string | null>(null);
  const [connectionFailed, setConnectionFailed] = useState(false);
  const [checking, setChecking] = useState(false);
  const [restorePrompt, setRestorePrompt] = useState<DraftPointer | null>(null);
  const csrf = useRef<string | null>(null);
  const closing = useRef(false);
  const generation = useRef(0);
  const channel = useRef<BroadcastChannel | null>(null);
  // Another tab announced a logout: its server call revokes this shared session before the
  // confirmation broadcast arrives, so an expiry seen meanwhile waits for that outcome.
  const peerLogout = useRef<number | null>(null);
  const deferredExpiry = useRef(false);
  const hasDeadline = Boolean(deadline);
  const isProtected = isProtectedApplicationPage(pathname);
  const identity = JSON.stringify([currentUser?.user_id, currentUser?.permissions, applicationAccess]);
  const operationGuards = useMemo(() => createOperationGuardRegistry(identity), [identity]);
  useLayoutEffect(() => () => operationGuards.clear(), [operationGuards]);

  const login = useCallback((notice: string | null) => {
    if (closing.current) return;
    closing.current = true;
    generation.current += 1;
    clearGraphLayoutSession();
    const path = safeReturnPath(`${window.location.pathname}${window.location.search}`);
    const target = new URL("/login", window.location.origin);
    if (notice) target.searchParams.set("notice", notice);
    target.searchParams.set("returnTo", path);
    window.location.replace(target.pathname + target.search);
  }, []);

  const expire = useCallback(() => {
    if (peerLogout.current !== null) { deferredExpiry.current = true; return; }
    login("session_expired");
  }, [login]);

  const apiFetch = useCallback(async (input: string, init: RequestInit = {}) => {
    if (closing.current) throw new DOMException("Session closed", "AbortError");
    const epoch = generation.current;
    const headers = new Headers(init.headers);
    const mutation = !["GET", "HEAD", "OPTIONS"].includes((init.method ?? "GET").toUpperCase());
    const endpoint = new URL(input, window.location.origin);
    const base = new URL(apiBaseUrl(), window.location.origin);
    if (endpoint.origin !== base.origin || !endpoint.pathname.startsWith(base.pathname + "/")) throw new Error("Unexpected API destination");
    if (mutation && csrf.current) headers.set("X-CSRF-Token", csrf.current);
    const response = await transportFetch(input, { ...init, headers, credentials: "same-origin", cache: "no-store" });
    if (closing.current || epoch !== generation.current) throw new DOMException("Session changed", "AbortError");
    if (response.status === 401) {
      const body = await response.clone().json().catch(() => ({}));
      if (["authentication_required", "session_expired", "session_revoked"].includes(body.code)) expire();
    }
    if (response.status === 403) {
      const body = await response.clone().json().catch(() => ({}));
      if (body.code === "application_access_denied") { setApplicationAccess("denied"); setCurrentUser(null); }
      else if (["user_disabled", "user_not_synchronized"].includes(body.code)) login("account_unavailable");
    }
    return response;
  }, [expire, login]);

  const probe = useCallback(async () => {
    if (closing.current) return;
    setChecking(true);
    try {
      const stateResponse = await transportFetch(`${apiBaseUrl()}/auth/session`, { credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(5000) });
      if (!stateResponse.ok) throw new Error("session_probe_failed");
      const state = await stateResponse.json() as SessionState;
      if (closing.current) return;
      csrf.current = state.csrf_token;
      setDeadline(state.authenticated ? state.idle_expires_at : null);
      if (!state.authenticated) {
        setCurrentUser(null); setApplicationAccess("checking"); setAuthReady(true); setConnectionFailed(false);
        // CHG-567 ACCTEND567-004: a session ended by disabling the account says so instead of "expired".
        // CHG-571 LOGINNOTICE571-001: without a csrf_token the server holds no session for this browser
        // (first visit, or the cookie is gone), so nothing expired: open the sign-in page without a notice.
        if (isProtectedApplicationPage(window.location.pathname)) {
          if (state.reason === "account_unavailable") login("account_unavailable");
          else if (state.csrf_token) expire();
          else login(null);
        }
        return;
      }
      const response = await apiFetch(`${apiBaseUrl()}/auth/me`);
      if (closing.current) return;
      if (response.status === 403) setApplicationAccess("denied");
      else if (response.ok) {
        const user = await response.json() as CurrentUser;
        setCurrentUser(user); setApplicationAccess("granted");
        csrf.current = user.csrf_token ?? state.csrf_token;
        setDeadline(user.idle_expires_at ?? state.idle_expires_at);
      } else throw new Error("session_profile_failed");
      setAuthReady(true); setConnectionFailed(false); setAuthFailed(false);
    } catch {
      if (!closing.current) { setConnectionFailed(true); setAuthFailed(true); }
    } finally { setChecking(false); }
  }, [apiFetch, expire, login]);

  useEffect(() => {
    (window as Window & { __NOMOSMART_AUTH_HYDRATED__?: boolean }).__NOMOSMART_AUTH_HYDRATED__ = true;
    document.getElementById("nomosmart-hydration-stalled")?.remove();
  }, []);
  useEffect(() => { const timer = window.setTimeout(() => { void probe(); }, 0); return () => window.clearTimeout(timer); }, [probe]);
  useEffect(() => {
    const broadcast = new BroadcastChannel("nomosmart-session-v2");
    channel.current = broadcast;
    const settlePeerLogout = () => {
      if (peerLogout.current !== null) window.clearTimeout(peerLogout.current);
      peerLogout.current = null;
      if (deferredExpiry.current) { deferredExpiry.current = false; login("session_expired"); }
    };
    broadcast.onmessage = event => {
      if (event.data?.type === "logout_started") {
        if (peerLogout.current !== null) window.clearTimeout(peerLogout.current);
        peerLogout.current = window.setTimeout(settlePeerLogout, 10000);
      } else if (event.data?.type === "logout") { deferredExpiry.current = false; login("logged_out"); }
      else if (event.data?.type === "logout_failed") settlePeerLogout();
      else if (event.data?.type === "activity" && typeof event.data.deadline === "string" && Number.isFinite(Date.parse(event.data.deadline))) setDeadline(event.data.deadline);
    };
    return () => {
      if (peerLogout.current !== null) window.clearTimeout(peerLogout.current);
      peerLogout.current = null; channel.current = null; broadcast.close();
    };
  }, [login]);

  useEffect(() => {
    if (!deadline || !authReady) return;
    // A deadline check is read-only. It never extends the shared session.
    const timer = window.setTimeout(() => { void probe(); }, Math.max(50, Date.parse(deadline) - Date.now() + 100));
    return () => window.clearTimeout(timer);
  }, [authReady, deadline, probe]);

  useEffect(() => {
    if (!authReady || !hasDeadline || closing.current) return;
    let lastSent = 0, pending = false;
    const activity = (event: Event) => {
      if (!event.isTrusted || document.visibilityState !== "visible" || pending || Date.now() - lastSent < 15000 || closing.current) return;
      pending = true; lastSent = Date.now();
      void apiFetch(`${apiBaseUrl()}/auth/activity`, { method: "POST" }).then(async response => {
        if (!response.ok) return;
        const result = await response.json() as { idle_expires_at: string };
        setDeadline(result.idle_expires_at);
        channel.current?.postMessage({ type: "activity", deadline: result.idle_expires_at });
      }).catch(() => { /* Retry only on the next genuine user action. */ }).finally(() => { pending = false; });
    };
    const events = ["pointerdown", "keydown", "touchstart", "scroll"];
    events.forEach(name => window.addEventListener(name, activity, { passive: true }));
    return () => events.forEach(name => window.removeEventListener(name, activity));
  }, [apiFetch, authReady, hasDeadline]);

  useEffect(() => {
    if (!deadline || !currentUser || !isProtected) return;
    const timer = window.setTimeout(() => {
      const captured = captureSessionDraft();
      if (!captured || closing.current) return;
      const nonce = randomDraftNonce(), returnPath = safeReturnPath(window.location.pathname + window.location.search);
      void apiJson<{ draft_id: string }>(apiFetch, "/auth/session-drafts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ form_key: captured.formKey, return_path: returnPath, nonce, payload: captured.payload }) }).then(created => {
        sessionStorage.setItem(draftStorage, JSON.stringify({ draftId: created.draft_id, nonce, returnPath }));
      }).catch(() => undefined);
    }, Math.max(0, Date.parse(deadline) - Date.now() - 10000));
    return () => window.clearTimeout(timer);
  }, [apiFetch, currentUser, deadline, isProtected]);

  useEffect(() => {
    if (!currentUser || !isProtected) return;
    try {
      const pointer = JSON.parse(sessionStorage.getItem(draftStorage) || "null") as DraftPointer | null;
      if (pointer && pointer.returnPath === window.location.pathname + window.location.search) {
        const timer = window.setTimeout(() => setRestorePrompt(pointer), 0);
        return () => window.clearTimeout(timer);
      }
    } catch { sessionStorage.removeItem(draftStorage); }
  }, [currentUser, isProtected, pathname]);

  const finishDraft = useCallback(async (restore: boolean) => {
    if (!restorePrompt) return;
    if (restore) {
      const saved = await restoreSessionDraft(apiFetch, restorePrompt.draftId, { return_path: restorePrompt.returnPath, nonce: restorePrompt.nonce });
      window.dispatchEvent(new CustomEvent("nomosmart:restore-session-draft", { detail: { formKey: saved.form_key, payload: saved.payload } }));
    } else await discardSessionDraft(apiFetch, restorePrompt.draftId, { return_path: restorePrompt.returnPath, nonce: restorePrompt.nonce });
    sessionStorage.removeItem(draftStorage); setRestorePrompt(null);
  }, [apiFetch, restorePrompt]);

  const logout = useCallback(async () => {
    if (closing.current) return;
    closing.current = true;
    generation.current += 1;
    operationGuards.clear(); clearGraphLayoutSession();
    setCurrentUser(null); setApplicationAccess("checking"); setAuthReady(false);
    channel.current?.postMessage({ type: "logout_started" });
    try {
      const response = await transportFetch(`${apiBaseUrl()}/auth/logout`, { method: "POST", headers: { "X-CSRF-Token": csrf.current || "" }, credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(8000) });
      if (!response.ok) throw new Error("logout_failed");
    } catch {
      channel.current?.postMessage({ type: "logout_failed" });
      window.location.replace("/login?notice=logout_incomplete");
      return;
    }
    sessionStorage.removeItem(draftStorage);
    channel.current?.postMessage({ type: "logout" });
    window.location.replace("/login?notice=logged_out");
  }, [operationGuards]);

  const userDisplayName = currentUser ? formatPersonName(currentUser, locale) || "NomoSmart" : "NomoSmart";
  const hasPermission = useCallback((module: string, fn: string, action: PermissionAction) => can(currentUser?.permissions ?? [], module, fn, action), [currentUser]);
  const canViewModule = useCallback((module: string) => canAnyView(currentUser?.permissions ?? [], module), [currentUser]);
  const value = useMemo(() => ({ tokens: null, installTokens: rejectRetiredTokens, currentUser, applicationAccess, authReady, authError, userDisplayName, apiFetch, logout, can: hasPermission, canViewModule, operationGuards }), [currentUser, applicationAccess, authReady, authError, userDisplayName, apiFetch, logout, hasPermission, canViewModule, operationGuards]);
  const ready = authReady && currentUser && applicationAccess === "granted";
  // CHG-534 DENY534-001/003: a denied account always lands on /access-denied; an admitted one never stays there.
  useEffect(() => {
    if (!isProtected) return;
    if (applicationAccess === "denied" && pathname !== "/access-denied") router.replace("/access-denied");
    else if (ready && pathname === "/access-denied") router.replace("/");
  }, [applicationAccess, isProtected, pathname, ready, router]);
  return <AuthContext.Provider value={value}><GraphLayoutSession identity={ready ? identity : null}><FeedbackProvider currentUser={currentUser} enabled={Boolean(ready)}>
    {!isProtected ? children : connectionFailed ? <AuthConnectionRecovery busy={checking} failed onRetry={() => { void probe(); }} /> : applicationAccess === "denied" ? <ApplicationAccessDenied /> : ready ? children : <><BrowserTitle label={t("authCheckingSession")} /><main className="auth-loading" role={authError ? "alert" : "status"}>{authError || t("authCheckingSession")}</main></>}
    {/* Focus stays in the prompt; Escape must not discard or restore a draft implicitly (CHG-576 MODAL576-001: shared Modal). */}
    {restorePrompt ? <Modal backdropClassName="modal-backdrop auth-session-backdrop" onEscape={() => undefined} aria-labelledby="draft-restore-title" className="auth-session-modal"><h2 id="draft-restore-title">{t("restoreDraftTitle")}</h2><p>{t("restoreDraftHelp")}</p><footer><button className="action-button secondary" onClick={() => { void finishDraft(false); }} type="button">{t("discardDraft")}</button><button className="action-button" onClick={() => { void finishDraft(true); }} type="button">{t("restoreDraft")}</button></footer></Modal> : null}
  </FeedbackProvider></GraphLayoutSession></AuthContext.Provider>;
}
export function useAuth() { const value = useContext(AuthContext); if (!value) throw new Error("useAuth must be used inside AuthProvider"); return value; }
