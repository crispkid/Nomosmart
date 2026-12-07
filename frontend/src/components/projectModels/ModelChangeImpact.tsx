"use client";

import { AlertTriangle, LoaderCircle } from "lucide-react";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { rebuildBlocked, type EmbeddingRebuildPlan, type ProjectModelChangeImpactItem } from "@/lib/api";
import { formatCount } from "@/lib/numberFormat";
import { useI18n } from "@/lib/i18nClient";

export type RebuildConsentState = { rebuild: boolean; estimate: boolean };
export const NO_REBUILD_CONSENT: RebuildConsentState = { rebuild: false, estimate: false };

/** The Embedding rebuild an impact list asks for, when the Embedding model changes (CHG-511). */
export function rebuildPlanOf(items: ProjectModelChangeImpactItem[]): EmbeddingRebuildPlan | null {
  return items.find((item) => item.embedding_rebuild)?.embedding_rebuild ?? null;
}

/** Ready to submit: impacts acknowledged, nothing blocks, and a required rebuild has both consents (REEMB511-001/002). */
export function impactReady(items: ProjectModelChangeImpactItem[], acknowledged: boolean, consent: RebuildConsentState) {
  const plan = rebuildPlanOf(items);
  if (!acknowledged || rebuildBlocked(plan)) return false;
  return !plan?.required || (consent.rebuild && consent.estimate);
}

const PROVIDER_NAMES: Record<string, string> = { openai: "OpenAI", gemini: "Gemini", claude: "Claude", anthropic: "Claude" };

/** Impact codes to acknowledge: every code shown for every project, in first-seen order. */
export function impactCodes(items: ProjectModelChangeImpactItem[]) {
  return Array.from(new Set(items.flatMap((item) => item.impacts)));
}

/**
 * CHG-510 PMOD510-003: what changing a project's models affects. The caller keeps the submit button
 * disabled until the user ticks "I understand"; the ticked codes are sent as acknowledged_impacts (D510-16).
 */
export function ModelChangeImpact({ items, loading, error, acknowledged, onAcknowledge, consent = NO_REBUILD_CONSENT, onConsent }: {
  items: ProjectModelChangeImpactItem[]; loading: boolean; error: string; acknowledged: boolean; onAcknowledge: (value: boolean) => void;
  consent?: RebuildConsentState; onConsent?: (value: RebuildConsentState) => void;
}) {
  const { t, format } = useI18n();
  if (loading) return <p className="field-note"><LoaderCircle aria-hidden="true" className="spin" size={16} /> {t("modelImpactLoading")}</p>;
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
    <EmbeddingRebuildSection items={items} consent={consent} onConsent={onConsent} />
    <label className="model-change-impact-ack"><input type="checkbox" checked={acknowledged} onChange={(event) => onAcknowledge(event.target.checked)} />{t("modelImpactAcknowledge")}</label>
  </div>;
}

/** CHG-511 REEMB511-001/002/009/010: what an Embedding change needs before it can be submitted. */
function EmbeddingRebuildSection({ items, consent, onConsent }: {
  items: ProjectModelChangeImpactItem[]; consent: RebuildConsentState; onConsent?: (value: RebuildConsentState) => void;
}) {
  const { t, format } = useI18n();
  const plan = rebuildPlanOf(items);
  if (!plan) return null;
  const documents = (rows: { document_id: string; title: string | null }[]) =>
    <ul>{rows.map((row) => <li key={row.document_id}>{row.title ?? row.document_id}</li>)}</ul>;
  if (rebuildBlocked(plan)) {
    return <FeedbackMessage tone="error" title={t("rebuildBlockedTitle")}>
      {plan.other_rebuild_running ? <p>{plan.other_rebuild_project_name ? format("rebuildBlockedOther", { name: plan.other_rebuild_project_name }) : t("rebuildBlockedOtherHidden")}</p> : null}
      {plan.documents_in_review.length ? <><p>{t("rebuildBlockedReviews")}</p>{documents(plan.documents_in_review)}</> : null}
      {plan.documents_processing.length ? <><p>{t("rebuildBlockedProcessing")}</p>{documents(plan.documents_processing)}</> : null}
      {plan.estimate.incompatible_documents.length ? <><p>{t("rebuildBlockedChunks")}</p>{documents(plan.estimate.incompatible_documents)}</> : null}
    </FeedbackMessage>;
  }
  if (!plan.required) return <p className="field-note">{t("rebuildNotNeeded")}</p>;
  const external = items.some((item) => item.external_services.some((service) => service.field === "embedding_model_id" && service.provider !== "custom"));
  const { estimate } = plan;
  return <div className="embedding-rebuild-consent" role="group" aria-labelledby="embedding-rebuild-title">
    <strong id="embedding-rebuild-title">{t("rebuildTitle")}</strong>
    <p>{t("rebuildExplain")}</p>
    <dl className="embedding-rebuild-estimate">
      <div><dt>{t("rebuildEstimateDocuments")}</dt><dd>{formatCount(estimate.document_count)}</dd></div>
      <div><dt>{t("rebuildEstimateChunks")}</dt><dd>{formatCount(estimate.chunk_count)}</dd></div>
      <div><dt>{t("rebuildEstimateTokens")}</dt><dd>{format("rebuildEstimateTokensValue", { count: formatCount(estimate.estimated_tokens) })}</dd></div>
    </dl>
    <p className="field-note">{t("rebuildEstimateNote")}</p>
    {external ? <p className="field-note">{t("rebuildExternalCost")}</p> : null}
    <label className="model-change-impact-ack"><input type="checkbox" checked={consent.rebuild} onChange={(event) => onConsent?.({ ...consent, rebuild: event.target.checked })} />{t("rebuildConsent")}</label>
    <label className="model-change-impact-ack"><input type="checkbox" checked={consent.estimate} onChange={(event) => onConsent?.({ ...consent, estimate: event.target.checked })} />{t("rebuildEstimateConsent")}</label>
  </div>;
}
