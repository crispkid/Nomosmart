"use client";

import { BrowserTitle } from "@/lib/browserTitle";

import { BrandMark } from "./BrandMark";
import { FeedbackMessage } from "./FeedbackMessage";
import { ShieldX } from "lucide-react";
import { useI18n } from "@/lib/i18nClient";

/** K003 (CHG-495 S01): full-page card without the workspace navigation.
 *  CHG-534 DENY534-002: only the message; no account, no buttons. */
export function ApplicationAccessDenied() {
  const { t } = useI18n();

  return (
    <main className="application-access-denied-page state-page"><BrowserTitle label={t("applicationAccessDeniedTitle")} />
      <header className="state-page-brand"><BrandMark size={24} /><span>NomoSmart</span></header>

      <section aria-labelledby="application-access-denied-title" className="application-access-denied-card state-card">
        <span className="state-card-icon tone-neutral"><ShieldX aria-hidden="true" size={24} /></span>
        <h1 id="application-access-denied-title">{t("applicationAccessDeniedTitle")}</h1>
        <FeedbackMessage tone="warning" announce>{t("applicationAccessDeniedGuidance")}</FeedbackMessage>
      </section>
    </main>
  );
}
