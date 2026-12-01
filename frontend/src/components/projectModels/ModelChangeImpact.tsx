"use client";

import { AlertTriangle, LoaderCircle } from "lucide-react";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import type { ProjectModelChangeImpactItem } from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";

const PROVIDER_NAMES: Record<string, string> = { openai: "OpenAI", gemini: "Gemini", claude: "Claude", anthropic: "Claude" };

/** Impact codes to acknowledge: every code shown for every project, in first-seen order. */
export function impactCodes(items: ProjectModelChangeImpactItem[]) {
  return Array.from(new Set(items.flatMap((item) => item.impacts)));
}

/**
 * CHG-510 PMOD510-003: what changing a project's models affects. The caller keeps the submit button
 * disabled until the user ticks "I understand"; the ticked codes are sent as acknowledged_impacts (D510-16).
 */
export function ModelChangeImpact({ items, loading, error, acknowledged, onAcknowledge }: {
  items: ProjectModelChangeImpactItem[]; loading: boolean; error: string; acknowledged: boolean; onAcknowledge: (value: boolean) => void;
}) {
  const { t, format } = useI18n();
  if (loading) return <p className="field-note"><LoaderCircle aria-hidden="true" className="spin" size={15} /> {t("modelImpactLoading")}</p>;
  if (error) return <FeedbackMessage tone="error">{error}</FeedbackMessage>;
  const codes = impactCodes(items);
  const processing = items.reduce((sum, item) => sum + item.processing_document_count, 0);
  const external = items.flatMap((item) => item.external_services);
  const incompatible = items.filter((item) => !item.chat_embedding_compatible);
  const lines: string[] = [];
  if (codes.includes("chat_change")) lines.push(t("modelImpactChat"));
  if (codes.includes("chat_model_prompt")) lines.push(t("modelImpactChatModelPrompt"));
  if (codes.includes("embedding_change")) lines.push(t("modelImpactEmbedding"));
  if (codes.includes("ocr_change")) lines.push(t("modelImpactOcr"));
  if (codes.includes("tagging_change")) lines.push(t("modelImpactTagging"));
  for (const service of external) {
    if (service.provider === "custom") lines.push(format("modelImpactCustomEndpoint", { host: service.endpoint_host ?? "-" }));
    else lines.push(format("modelImpactExternal", { provider: PROVIDER_NAMES[service.provider] ?? service.provider }));
  }
  if (codes.includes("validation_rerun")) lines.push(t("modelImpactValidation"));
  if (processing) lines.push(format("modelImpactProcessing", { count: processing }));
  return <div className="model-change-impact" role="group" aria-labelledby="model-change-impact-title">
    <div className="model-change-impact-title"><AlertTriangle aria-hidden="true" size={18} /><strong id="model-change-impact-title">{t("modelImpactTitle")}</strong></div>
    {lines.length ? <ul>{Array.from(new Set(lines)).map((line) => <li key={line}>{line}</li>)}</ul> : <p className="field-note">{t("modelImpactNone")}</p>}
    {incompatible.length ? <FeedbackMessage tone="warning" title={t("modelImpactIncompatibleTitle")}>
      <ul>{incompatible.map((item) => <li key={item.project_id}>{item.project_name}</li>)}</ul>
    </FeedbackMessage> : null}
    <label className="model-change-impact-ack"><input type="checkbox" checked={acknowledged} onChange={(event) => onAcknowledge(event.target.checked)} />{t("modelImpactAcknowledge")}</label>
  </div>;
}
