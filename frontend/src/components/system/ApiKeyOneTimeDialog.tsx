"use client";

import { useRef, useState, type RefObject } from "react";
import { flushSync } from "react-dom";
import { Eye, EyeOff, KeyRound, X } from "lucide-react";
import { FeedbackConfirm } from "@/components/FeedbackConfirm";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { Modal } from "@/components/Modal";
import type { TranslationKey } from "@/lib/i18nClient";

type ApiKeyOneTimeDialogProps = {
  apiKey: { name: string; key: string };
  dialogRef: RefObject<HTMLElement | null>;
  format: (key: TranslationKey, values: Record<string, string>) => string;
  onClose: () => void;
  t: (key: TranslationKey) => string;
};

/**
 * One-time display of a newly issued API key (OPT424-038). CHG-538 UIFIX538-006: the key cannot be shown again, so
 * Escape and a click on the backdrop do not close the dialog; only the close buttons do. A copy that fails says so.
 * APIKEY-002: the key is hidden until it is shown, and closing asks once more.
 */
export function ApiKeyOneTimeDialog({ apiKey, dialogRef, format, onClose, t }: ApiKeyOneTimeDialogProps) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const [shown, setShown] = useState(false);
  const [closing, setClosing] = useState(false);
  const closeRef = useRef<HTMLButtonElement>(null);
  function keepOpen() {
    flushSync(() => setClosing(false));  // the close button is enabled again before it takes the focus back
    closeRef.current?.focus();
  }
  async function copyKey() {
    try {
      await navigator.clipboard.writeText(apiKey.key);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  }
  // CHG-576 MODAL576-001: the shared Modal keeps focus inside; Escape is ignored and there is no backdrop close.
  return <Modal backdropClassName="system-modal-backdrop" dialogRef={dialogRef} onEscape={() => undefined} aria-labelledby="system-api-key-onetime-title" className="system-reauth-modal system-api-key-onetime-modal">
      <header><span><KeyRound size={20} /></span><div><small>{t("systemApiKeys")}</small><h2 id="system-api-key-onetime-title">{format("systemApiKeyOneTimeTitle", { name: apiKey.name })}</h2></div><button aria-label={t("close")} className="modal-close-button" onClick={() => setClosing(true)} type="button"><X size={18} /></button></header>
      <div className="system-api-key-once" role="status"><KeyRound size={18} /><div><code aria-label={shown ? undefined : t("systemApiKeyHidden")}>{shown ? apiKey.key : "•".repeat(24)}</code><small>{t("systemApiKeyOneTimeHelp")}</small></div></div>
      {copyState === "failed" ? <FeedbackMessage tone="error">{t("systemApiKeyCopyFailed")}</FeedbackMessage> : null}
      {copyState === "copied" ? <FeedbackMessage tone="success">{t("systemApiKeyCopied")}</FeedbackMessage> : null}
      {closing ? <FeedbackConfirm cancelLabel={t("systemApiKeyKeepOpen")} confirmLabel={t("close")} onCancel={keepOpen} onConfirm={onClose} title={t("systemApiKeyCloseConfirm")}>{t("systemApiKeyCloseConfirmHelp")}</FeedbackConfirm> : null}
      <footer><button aria-pressed={shown} className="action-button secondary" onClick={() => setShown(!shown)} type="button">{shown ? <EyeOff size={16} /> : <Eye size={16} />} {t(shown ? "systemApiKeyHide" : "systemApiKeyShow")}</button><button className="action-button secondary" onClick={() => { void copyKey(); }} type="button">{t("systemApiKeyCopy")}</button><button ref={closeRef} className="action-button" disabled={closing} onClick={() => setClosing(true)} type="button">{t("close")}</button></footer>
  </Modal>;
}
