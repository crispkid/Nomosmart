"use client";

import { useCallback, useMemo, useState } from "react";
import { Cpu, LoaderCircle, Pencil, Save, X } from "lucide-react";
import { DropdownSelect } from "@/components/DropdownSelect";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { ModelChangeImpact, NO_REBUILD_CONSENT, impactCodes, impactReady, rebuildPlanOf, useEstimatePolling, type RebuildConsentState } from "@/components/projectModels/ModelChangeImpact";
import {
  getProject, getProjectModelChangeImpact, listModels, rebuildConsent, updateProject,
  type AIModelResponse, type ApiError, type ApiFetch, type ProjectModelChangeImpactItem, type ProjectResponse
} from "@/lib/api";
import type { TranslationKey } from "@/lib/i18nClient";
import { compatibleEmbeddingModels, isUsableModel } from "@/lib/modelPairing";
import { isNativeOcrModel } from "@/lib/nativeOcrModels";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { useReadResource } from "@/lib/useReadResource";

type ModelField = "llm_model_id" | "embedding_model_id" | "ocr_model_id" | "tagging_model_id";
const FIELDS: { field: ModelField; type: string; label: TranslationKey }[] = [
  { field: "llm_model_id", type: "Chat", label: "labelChat" },
  { field: "embedding_model_id", type: "Embedding", label: "projectsEmbeddingModel" },
  { field: "ocr_model_id", type: "OCR", label: "labelPdfRecognition" },
  { field: "tagging_model_id", type: "Tagging", label: "labelTagging" },
];

/**
 * CHG-510 PMOD510-001..003: the project's models. Project Owners change them through `PUT /projects/{id}` (the backend
 * checks ownership and the Chat/Embedding pairing); before saving they confirm the listed impacts. Others read only.
 */
export function ProjectModelSettings({ apiFetch, project, onSaved, t, format }: {
  apiFetch: ApiFetch; project: ProjectResponse; onSaved: (project: ProjectResponse) => void;
  t: (key: TranslationKey) => string; format: (key: TranslationKey, params: Record<string, string | number>) => string;
}) {
  const canEdit = project.is_owner;
  const readModels = useCallback((signal: AbortSignal) => listModels(apiFetch, undefined, signal), [apiFetch]);
  const modelsRead = useReadResource<AIModelResponse[]>(readModels, `project-models:${project.id}`, true, { keepData: true });
  const models = useMemo(() => modelsRead.data ?? [], [modelsRead.data]);
  const current: Record<ModelField, string> = {
    llm_model_id: project.llm_model_id ?? "", embedding_model_id: project.embedding_model_id ?? "",
    ocr_model_id: project.ocr_model_id ?? "", tagging_model_id: project.tagging_model_id ?? "",
  };
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<ModelField, string>>(current);
  const [impact, setImpact] = useState<{ items: ProjectModelChangeImpactItem[]; loading: boolean; error: string } | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [consent, setConsent] = useState<RebuildConsentState>(NO_REBUILD_CONSENT);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<ApiError | Error | null>(null);
  const [saved, setSaved] = useState(false);

  const byId = new Map(models.map((model) => [model.id, model]));
  const defaultTagging = models.find((model) => model.model_type === "Tagging" && model.is_default && isUsableModel(model));
  const usable = (type: string) => models.filter((model) => model.model_type === type && (type === "OCR" ? isNativeOcrModel(model) : isUsableModel(model)));
  const chat = byId.get(draft.llm_model_id) ?? null;
  const options = (type: string) => type === "Embedding" ? compatibleEmbeddingModels(chat, usable("Embedding")) : usable(type);
  // PMOD510-002: a Chat model that no longer accepts the chosen Embedding model blocks saving until it is changed.
  const embeddingIncompatible = Boolean(draft.embedding_model_id && chat && !options("Embedding").some((model) => model.id === draft.embedding_model_id));
  const changed = FIELDS.filter(({ field }) => draft[field] && draft[field] !== current[field]).map(({ field }) => field);
  const missing = FIELDS.filter(({ field }) => !draft[field]).length > 0;

  const nameOf = (field: ModelField) => {
    const model = byId.get(current[field]);
    if (field === "tagging_model_id" && !current[field]) return defaultTagging ? format("projectModelsSystemDefault", { name: defaultTagging.name }) : t("projectModelsNoDefaultTagging");
    return model ? `${model.name} · ${model.provider}` : current[field] ? current[field] : "—";
  };

  function startEdit() {
    setDraft({ ...current, tagging_model_id: current.tagging_model_id || defaultTagging?.id || "" });
    setImpact(null); setAcknowledged(false); setConsent(NO_REBUILD_CONSENT); setError(null); setSaved(false); setEditing(true);
  }

  async function review() {
    if (!changed.length || embeddingIncompatible || missing) return;
    setAcknowledged(false); setConsent(NO_REBUILD_CONSENT); setImpact({ items: [], loading: true, error: "" });
    try {
      const selection = Object.fromEntries(changed.map((field) => [field, draft[field]]));
      setImpact({ items: await getProjectModelChangeImpact(apiFetch, [project.id], selection), loading: false, error: "" });
    } catch (caught) {
      setImpact({ items: [], loading: false, error: operationalErrorMessage(caught, t, format, "apiGenericError") });
    }
  }

  // CHG-610 RBEST610-001: the estimate counts in the background; ask again quietly until its numbers are ready.
  async function refreshEstimate() {
    try {
      const selection = Object.fromEntries(changed.map((field) => [field, draft[field]]));
      const items = await getProjectModelChangeImpact(apiFetch, [project.id], selection);
      setImpact((value) => value ? { items, loading: false, error: "" } : value);
    } catch (caught) {
      setImpact((value) => value ? { items: [], loading: false, error: operationalErrorMessage(caught, t, format, "apiGenericError") } : value);
    }
  }
  useEstimatePolling(impact?.items, Boolean(impact?.loading || impact?.error), refreshEstimate);

  async function save() {
    if (!impact || !impactReady(impact.items, acknowledged, consent) || saving) return;
    const plan = rebuildPlanOf(impact.items);
    setSaving(true); setError(null);
    try {
      // Every model is sent so a project without a tagging model gets one together with the change (TAGM510-002).
      await updateProject(apiFetch, project.id, {
        lock_version: project.lock_version,
        llm_model_id: draft.llm_model_id, embedding_model_id: draft.embedding_model_id,
        ocr_model_id: draft.ocr_model_id, tagging_model_id: draft.tagging_model_id,
        impact_acknowledged: true, acknowledged_impacts: impactCodes(impact.items),
        // CHG-511 REEMB511-001/002: the rebuild consent and the numbers the user saw.
        embedding_rebuild_consent: plan?.required ? rebuildConsent(plan) : null,
      });
      onSaved(await getProject(apiFetch, project.id));
      setEditing(false); setImpact(null); setSaved(true);
    } catch (caught) {
      setError(caught as ApiError | Error);
    } finally { setSaving(false); }
  }

  return <section className="panel project-settings-section" aria-labelledby="project-model-settings-title">
    <div className="panel-header">
      <div><h2 id="project-model-settings-title"><Cpu aria-hidden="true" size={18} />{t("projectModelsTitle")}</h2><p>{t(canEdit ? "projectModelsOwnerHelp" : "projectModelsReadOnlyHelp")}</p></div>
      {canEdit && !editing ? <button className="action-button secondary" disabled={modelsRead.status !== "ready"} onClick={startEdit} type="button"><Pencil size={16} />{t("projectModelsEdit")}</button> : null}
    </div>
    {modelsRead.status === "error" ? <FeedbackMessage tone="error">{operationalErrorMessage(modelsRead.error, t, format, "apiGenericError")}</FeedbackMessage> : null}
    {error ? <FeedbackMessage tone="error"><strong>{operationalErrorMessage(error, t, format, "apiGenericError")}</strong></FeedbackMessage> : null}
    {saved ? <FeedbackMessage tone="success">{t("projectModelsSaved")}</FeedbackMessage> : null}
    {!editing ? <dl className="project-settings-list">
      {FIELDS.map(({ field, label }) => <div key={field}><dt>{t(label)}</dt><dd>{nameOf(field)}</dd></div>)}
    </dl> : impact ? <form className="project-settings-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <ModelChangeImpact items={impact.items} loading={impact.loading} error={impact.error} acknowledged={acknowledged} onAcknowledge={setAcknowledged} consent={consent} onConsent={setConsent} onRetryEstimate={() => void review()} />
      <div className="project-settings-actions">
        <button className="action-button secondary" disabled={saving} onClick={() => setImpact(null)} type="button">{t("modelImpactBack")}</button>
        <button className="action-button" disabled={saving || impact.loading || Boolean(impact.error) || !impactReady(impact.items, acknowledged, consent)} type="submit">{saving ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}{t("save")}</button>
      </div>
    </form> : <form className="project-settings-form" onSubmit={(event) => { event.preventDefault(); void review(); }}>
      {FIELDS.map(({ field, type, label }) => <label key={field}><span>{t(label)}</span>
        <DropdownSelect value={draft[field]} onChange={(event) => setDraft((value) => ({ ...value, [field]: event.target.value }))}>
          {!draft[field] ? <option value="">{t("projectModelsChoose")}</option> : null}
          {options(type).map((model) => <option key={model.id} value={model.id}>{model.name} · {model.provider}</option>)}
          {draft[field] && !options(type).some((model) => model.id === draft[field]) ? <option value={draft[field]}>{byId.get(draft[field])?.name ?? draft[field]}</option> : null}
        </DropdownSelect>
        {field === "embedding_model_id" && embeddingIncompatible ? <small className="field-error">{t("projectModelsEmbeddingIncompatible")}</small> : null}
      </label>)}
      <div className="project-settings-actions">
        <button className="action-button secondary" onClick={() => setEditing(false)} type="button"><X size={16} />{t("cancel")}</button>
        <button className="action-button" disabled={!changed.length || embeddingIncompatible || missing} type="submit">{t("modelImpactReview")}</button>
      </div>
    </form>}
  </section>;
}
