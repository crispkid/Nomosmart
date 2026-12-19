"use client";

import { useCallback, useMemo, useState } from "react";
import { ArrowRightLeft, LoaderCircle, RefreshCw, X } from "lucide-react";
import { DataTable } from "@/components/DataTable";
import { DropdownSelect } from "@/components/DropdownSelect";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { Modal } from "@/components/Modal";
import { SettingsCard } from "@/components/SettingsCard";
import { useAuth } from "@/components/AuthProvider";
import { EmbeddingRebuildProgress } from "@/components/projectModels/EmbeddingRebuildGuard";
import { ModelChangeImpact, NO_REBUILD_CONSENT, impactCodes, impactReady, rebuildPlanOf, useEstimatePolling, type RebuildConsentState } from "@/components/projectModels/ModelChangeImpact";
import {
  changeProjectEmbedding, getEmbeddingChangeImpact, getEmbeddingChangeOverview, listModels, rebuildConsent,
  type AIModelResponse, type EmbeddingChangeOverview, type EmbeddingChangeProject, type ProjectModelChangeImpactItem
} from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";
import { compatibleEmbeddingModels, isUsableModel } from "@/lib/modelPairing";
import { formatCount } from "@/lib/numberFormat";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { useReadResource } from "@/lib/useReadResource";

/**
 * CHG-511 REEMB511-011 (Q511-7 B): change one project's Embedding model at a time from System Management, without
 * being a project member. System Management view reads; edit changes. While any rebuild runs every change waits
 * (REEMB511-010), and the running rebuild is shown at the top.
 */
export function EmbeddingChangePanel() {
  const { apiFetch, can } = useAuth();
  const { t, format } = useI18n();
  const allowed = can("System", "ProjectSettings", "view"); // CHG-513: the panel follows the System ProjectSettings area permission.
  const editable = can("System", "ProjectSettings", "edit");
  const [target, setTarget] = useState<EmbeddingChangeProject | null>(null);
  const [notice, setNotice] = useState("");
  const read = useCallback((signal: AbortSignal) => getEmbeddingChangeOverview(apiFetch, signal), [apiFetch]);
  const overview = useReadResource<EmbeddingChangeOverview>(read, "embedding-changes", allowed, {
    keepData: true, poll: (result) => ("data" in result && result.data.current_run ? 3000 : null),
  });
  const rows = useMemo(() => overview.data?.projects ?? [], [overview.data]);
  if (!allowed) return null;
  const running = overview.data?.current_run ?? null;

  return <SettingsCard panel="embedding-change" title={t("embeddingChangeTitle")} description={t("embeddingChangeHelp")}>
    <div className="embedding-change-toolbar">
      <button className="action-button secondary" type="button" onClick={() => overview.reload()}><RefreshCw size={16} />{t("refresh")}</button>
    </div>
    {running ? <FeedbackMessage tone="info" title={format("embeddingChangeRunning", { name: running.project_name ?? "-" })}>
      <EmbeddingRebuildProgress run={running} />
      <p className="field-note">{t("embeddingChangeRunningHelp")}</p>
    </FeedbackMessage> : <p className="field-note">{t("embeddingChangeIdle")}</p>}
    {notice ? <FeedbackMessage tone="success">{notice}</FeedbackMessage> : null}
    {overview.status === "error" ? <FeedbackMessage tone="error">{operationalErrorMessage(overview.error, t, format, "projectSettingsLoadFailed")}</FeedbackMessage> : null}
    {overview.status !== "loading" && !rows.length ? <p className="field-note">{t("projectSettingsEmpty")}</p> : null}
    {rows.length ? <DataTable rows={rows} rowKey={row => row.id} wrapClassName="project-settings-table" columns={[
      { key: "name", header: t("projectSettingsProject"), rowHeader: true, cell: row => <strong>{row.name}</strong> },
      { key: "embedding", header: t("reportModelTypeEmbedding"), cell: row => row.embedding_model?.name ?? <span className="field-note">{t("projectSettingsNotSet")}</span> },
      { key: "chat", header: t("labelChat"), cell: row => row.llm_model?.name ?? "-" },
      { key: "documents", header: t("embeddingChangeDocuments"), cell: row => formatCount(row.document_count) },
      { key: "blocking", header: t("embeddingChangeState"), cell: row => row.documents_in_review || row.documents_processing
        ? <span className="field-note">{format("embeddingChangeBusy", { review: row.documents_in_review, processing: row.documents_processing })}</span>
        : <span className="field-note">{t("embeddingChangeReady")}</span> },
      ...(editable ? [{ key: "action", headerLabel: t("systemActionsColumn"), className: "approval-administration-nowrap", cell: (row: EmbeddingChangeProject) =>
        <button className="action-button secondary" type="button" disabled={Boolean(running)} title={running ? t("embeddingChangeRunningHelp") : undefined}
          onClick={() => { setNotice(""); setTarget(row); }}><ArrowRightLeft size={16} />{t("embeddingChangeAction")}</button> }] : []),
    ]} /> : null}
    {target ? <EmbeddingChangeDialog project={target} onClose={() => setTarget(null)}
      onDone={(message) => { setTarget(null); setNotice(message); overview.reload(); }} /> : null}
  </SettingsCard>;
}

function EmbeddingChangeDialog({ project, onClose, onDone }: { project: EmbeddingChangeProject; onClose: () => void; onDone: (message: string) => void }) {
  const { apiFetch } = useAuth();
  const { t, format } = useI18n();
  const [modelId, setModelId] = useState("");
  const [impact, setImpact] = useState<{ items: ProjectModelChangeImpactItem[]; loading: boolean; error: string } | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [consent, setConsent] = useState<RebuildConsentState>(NO_REBUILD_CONSENT);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const readModels = useCallback((signal: AbortSignal) => listModels(apiFetch, undefined, signal), [apiFetch]);
  const models = useReadResource<AIModelResponse[]>(readModels, "embedding-change-models", true);
  const chat = (models.data ?? []).find(model => model.id === project.llm_model?.id) ?? null;
  // The project's Chat model decides which Embedding models fit (CHG-510 PMOD510-002).
  const options = compatibleEmbeddingModels(chat, (models.data ?? []).filter(model => model.model_type === "Embedding" && isUsableModel(model)))
    .filter(model => model.id !== project.embedding_model?.id);

  async function review() {
    if (!modelId) return;
    setAcknowledged(false); setConsent(NO_REBUILD_CONSENT); setError(""); setImpact({ items: [], loading: true, error: "" });
    try { setImpact({ items: [await getEmbeddingChangeImpact(apiFetch, { project_id: project.id, embedding_model_id: modelId })], loading: false, error: "" }); }
    catch (failure) { setImpact({ items: [], loading: false, error: operationalErrorMessage(failure, t, format, "apiGenericError") }); }
  }
  // CHG-610 RBEST610-001: the estimate counts in the background; ask again quietly until its numbers are ready.
  async function refreshEstimate() {
    try {
      const item = await getEmbeddingChangeImpact(apiFetch, { project_id: project.id, embedding_model_id: modelId });
      setImpact((current) => current ? { items: [item], loading: false, error: "" } : current);
    } catch (failure) { setImpact((current) => current ? { items: [], loading: false, error: operationalErrorMessage(failure, t, format, "apiGenericError") } : current); }
  }
  useEstimatePolling(impact?.items, Boolean(impact?.loading || impact?.error), refreshEstimate);
  async function submit() {
    if (!impact || !impactReady(impact.items, acknowledged, consent) || busy) return;
    const plan = rebuildPlanOf(impact.items);
    setBusy(true); setError("");
    try {
      const result = await changeProjectEmbedding(apiFetch, { project_id: project.id, embedding_model_id: modelId,
        embedding_rebuild_consent: plan?.required ? rebuildConsent(plan) : null,
        impact_acknowledged: true, acknowledged_impacts: impactCodes(impact.items) });
      onDone(result.rebuild ? format("embeddingChangeStarted", { name: project.name }) : format("embeddingChangeApplied", { name: project.name }));
    } catch (failure) {
      setError(operationalErrorMessage(failure, t, format, "apiGenericError"));
    } finally { setBusy(false); }
  }

  return <Modal aria-labelledby="embedding-change-title" className="modal-panel modal-compact" onBackdropMouseDown={() => { if (!busy) onClose(); }} onEscape={() => { if (!busy) onClose(); }}>
    <div className="modal-header"><div><p className="eyebrow">{project.name}</p><h2 id="embedding-change-title">{t("embeddingChangeAction")}</h2></div>
      <button aria-label={t("close")} className="icon-button" disabled={busy} onClick={onClose} type="button"><X size={18} /></button></div>
    {error ? <FeedbackMessage tone="error">{error}</FeedbackMessage> : null}
    {impact ? <form onSubmit={event => { event.preventDefault(); void submit(); }}>
      <ModelChangeImpact items={impact.items} loading={impact.loading} error={impact.error} acknowledged={acknowledged} onAcknowledge={setAcknowledged} consent={consent} onConsent={setConsent} onRetryEstimate={() => void review()} />
      <div className="modal-actions"><button className="action-button secondary" disabled={busy} onClick={() => setImpact(null)} type="button">{t("modelImpactBack")}</button>
        <button className="action-button" disabled={busy || impact.loading || Boolean(impact.error) || !impactReady(impact.items, acknowledged, consent)} type="submit">
          {busy ? <LoaderCircle className="spin" size={16} /> : null}{t("embeddingChangeConfirm")}</button></div>
    </form> : <form onSubmit={event => { event.preventDefault(); void review(); }}>
      <p className="field-note">{format("embeddingChangeCurrent", { name: project.embedding_model?.name ?? "-" })}</p>
      <label className="field-stack"><span>{t("embeddingChangeNewModel")}</span>
        <DropdownSelect disabled={busy || models.status === "loading"} value={modelId} onChange={event => setModelId(event.target.value)}>
          <option value="">{t("projectModelsChoose")}</option>{options.map(model => <option key={model.id} value={model.id}>{model.name} · {model.provider}</option>)}
        </DropdownSelect></label>
      <p className="field-note">{t("projectSettingsEmbeddingFiltered")}</p>
      <div className="modal-actions"><button className="action-button secondary" disabled={busy} onClick={onClose} type="button">{t("cancel")}</button>
        <button className="action-button" disabled={busy || !modelId} type="submit">{t("modelImpactReview")}</button></div>
    </form>}
  </Modal>;
}
