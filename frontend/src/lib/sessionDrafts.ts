const sensitiveParts = ["password", "otp", "secret", "credential", "api_key", "apikey", "authorization", "bearer", "pkce", "private_key", "refresh", "csrf", "session_id", "verifier"];
// CHG-566: "token" is sensitive only as a whole word (access_token, csrf_token, token_ttl). Plural counts such as the OCR
// output token limits are ordinary settings and are kept in the draft.
const sensitiveWords = ["token"];

type CapturedSessionDraft = {
  formKey: string;
  payload: Record<string, string | number | boolean | null | Array<string | number | boolean | null>>;
};

export function randomDraftNonce(): string {
  const bytes = new Uint8Array(18);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function captureSessionDraft(): CapturedSessionDraft | null {
  const form = document.querySelector<HTMLElement>("[data-session-draft-key]");
  const formKey = form?.dataset.sessionDraftKey;
  if (!form || !formKey) return null;
  const payload: CapturedSessionDraft["payload"] = {};
  form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("[data-session-draft-field]").forEach((field) => {
    const key = field.dataset.sessionDraftField || field.name;
    if (!key || isSensitiveField(key, field)) return;
    if (field instanceof HTMLInputElement && field.type === "file") return;
    if (field instanceof HTMLInputElement && field.type === "checkbox") {
      payload[key] = field.checked;
      return;
    }
    if (field.hasAttribute("data-session-draft-raw")) {
      payload[key] = field.value;
      return;
    }
    if (field instanceof HTMLInputElement && field.type === "number") {
      // CHG-538 UIFIX538-015: a blank number field stays blank (null), it is never restored as 0.
      payload[key] = field.value.trim() === "" ? null : Number(field.value);
      return;
    }
    if (field instanceof HTMLSelectElement && field.multiple) {
      payload[key] = Array.from(field.selectedOptions, (option) => option.value);
      return;
    }
    payload[key] = field.value;
  });
  return Object.keys(payload).length ? { formKey, payload } : null;
}

function isSensitiveField(key: string, field?: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement): boolean {
  const haystack = `${key} ${field?.name ?? ""} ${field?.id ?? ""} ${field instanceof HTMLInputElement ? field.type : ""}`
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2").toLowerCase().replace(/-/g, "_");
  const words = haystack.split(/[^a-z0-9]+/);
  return sensitiveParts.some((part) => haystack.includes(part)) || sensitiveWords.some((word) => words.includes(word));
}
