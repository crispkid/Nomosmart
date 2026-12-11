export type RuntimeConfig = {
  appOrigin: string;
  apiBaseUrl: string;
  authLogoutTimeoutMs?: number;
  uploadWaitNoticeMs?: number;
  feedbackToastDurationMs?: number;
  feedbackToastVisibleLimit?: number;
  feedbackRecentLimit?: number;
  graphLayoutCacheMaxEntries?: number;
  graphLayoutCacheMaxNodes?: number;
};

declare global {
  interface Window {
    __NOMOSMART_RUNTIME_CONFIG__?: RuntimeConfig;
  }
}

const defaults: RuntimeConfig = {
  appOrigin: "http://127.0.0.1:3000",
  apiBaseUrl: "/api/backend",
};

export function runtimeConfig(): RuntimeConfig {
  if (typeof window !== "undefined" && window.__NOMOSMART_RUNTIME_CONFIG__) {
    return window.__NOMOSMART_RUNTIME_CONFIG__;
  }
  return defaults;
}
