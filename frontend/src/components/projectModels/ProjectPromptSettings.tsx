"use client";

import { useCallback, useState } from "react";
import { Check, LoaderCircle, MessageSquareText, Save, Tags, X } from "lucide-react";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { PromptWorkbench } from "@/components/prompts/PromptWorkbench";
import {
  activateProjectPrompt, deactivateProjectPrompt, listProjectPrompts, saveProjectPrompt,
  type ApiFetch, type ProjectResponse, type SystemPromptResponse
} from "@/lib/api";
import { formatDateMinute } from "@/lib/dateFormat";
import { useI18n, type TranslationKey } from "@/lib/i18nClient";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { PROMPT_LIMIT, promptLength } from "@/lib/promptLength";
import { useReadResource } from "@/lib/useReadResource";

type ProjectPromptType = "Chat" | "Tagging";

/**
 * CHG-510 PRMT510-002: the project's own Chat and Tagging prompt layers. The Project Owner saves versions, enables
 * and disables them (the backend checks ownership); other members read the content, versions and preview.
 */
export function ProjectPromptSettings({ apiFetch, project, t, format }: {
  apiFetch: ApiFetch; project: ProjectResponse;
  t: (key: TranslationKey) => string; format: (key: TranslationKey, params: Record<string, string | number>) => string;
}) {
  const canEdit = project.is_owner;
  const [tab, setTab] = useState<ProjectPromptType>("Chat");
  const read = useCallback((signal: AbortSignal) => listProjectPrompts(apiFetch, project.id, signal), [apiFetch, project.id]);
  const prompts = useReadResource<SystemPromptResponse[]>(read, `project-prompts:${project.id}`, true, { keepData: true });
  const prompt = (prompts.data ?? []).find((item) => item.model_type === tab) ?? null;
  // CHG-538 UIFIX538-012: the editor remounts when a new version is read, so the outcome notice lives here and stays
  // until the prompt is edited again (or another tab is opened).
  const [notice, setNotice] = useState("");
  return <section className="panel project-settings-section" aria-labelledby="project-prompt-settings-title">
    <div className="panel-header"><div><h2 id="project-prompt-settings-title">{t("projectPromptsTitle")}</h2><p>{t(canEdit ? "projectPromptsOwnerHelp" : "projectPromptsReadOnlyHelp")}</p></div></div>
    <div className="ws-tabs" role="tablist" aria-label={t("projectPromptsTitle")}>
      {(["Chat", "Tagging"] as const).map((type) => <button aria-selected={tab === type} className="ws-tab" key={type} onClick={() => { setTab(type); setNotice(""); }} role="tab" type="button">
        {type === "Chat" ? <MessageSquareText aria-hidden="true" size={16} /> : <Tags aria-hidden="true" size={16} />}{t(type === "Chat" ? "projectPromptsChatTab" : "projectPromptsTaggingTab")}</button>)}
    </div>
    {prompts.status === "error" ? <FeedbackMessage tone="error">{operationalErrorMessage(prompts.error, t, format, "apiGenericError")}</FeedbackMessage> : null}
    {prompts.status === "ready" || prompts.data ? <ProjectPromptEditor key={`${tab}:${prompt?.current_version_id ?? "none"}`} apiFetch={apiFetch} canEdit={canEdit} format={format}
      modelType={tab} notice={notice} onChanged={() => prompts.reload()} onNotice={setNotice} project={project} prompt={prompt} t={t} /> : <p className="field-note"><LoaderCircle className="spin" size={16} /> {t("loadingData")}</p>}
  </section>;
}

export function ProjectPromptEditor({ apiFetch, canEdit, format, modelType, notice, onChanged, onNotice, project, prompt, t }: {
  apiFetch: ApiFetch; canEdit: boolean; modelType: ProjectPromptType; project: ProjectResponse; prompt: SystemPromptResponse | null;
  notice: string; onNotice: (text: string) => void;
  onChanged: () => void; t: (key: TranslationKey) => string; format: (key: TranslationKey, params: Record<string, string | number>) => string;
}) {
  const { locale } = useI18n();
  const baseline = prompt?.content ?? "";
  const [draft, setDraft] = useState(baseline);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const blank = !draft.trim();
  const length = promptLength(draft);
  function edit(next: string) { setDraft(next); onNotice(""); }

  async function act(write: () => Promise<unknown>, done: TranslationKey) {
    setBusy(true); setError(""); onNotice("");
    try { await write(); onNotice(t(done)); onChanged(); }
    catch (caught) { setError(operationalErrorMessage(caught, t, format, "apiGenericError")); }
    finally { setBusy(false); }
  }

  return <div className="project-prompt-editor">
    {error ? <FeedbackMessage tone="error">{error}</FeedbackMessage> : null}
    {notice ? <FeedbackMessage tone="success">{notice}</FeedbackMessage> : null}
    <p className="field-note">{prompt ? format("projectPromptsStatus", { version: prompt.current_version_number ?? "—", state: t(prompt.is_active ? "systemEnabled" : "systemDisabled") }) : t("projectPromptsNone")}</p>
    <label className="field-stack"><span>{t("systemPromptContent")}</span>
      <textarea aria-invalid={length > PROMPT_LIMIT} readOnly={!canEdit || busy} rows={8} value={draft} onChange={(event) => edit(event.target.value)} placeholder={t(modelType === "Chat" ? "projectPromptsChatPlaceholder" : "projectPromptsTaggingPlaceholder")} />
      <small>{format("systemPromptLength", { count: length, max: PROMPT_LIMIT })}</small></label>
    {length > PROMPT_LIMIT ? <FeedbackMessage tone="error">{format("systemPromptTooLong", { count: length, max: PROMPT_LIMIT })}</FeedbackMessage> : null}
    {canEdit ? <div className="project-settings-actions">
      <button className="action-button secondary" disabled={busy || !prompt || prompt.is_active || !baseline.trim()} onClick={() => void act(() => activateProjectPrompt(apiFetch, project.id, modelType, prompt?.current_version_id), "systemPromptActivated")} type="button"><Check size={16} />{t("systemEnable")}</button>
      <button className="action-button secondary" disabled={busy || !prompt?.is_active} onClick={() => void act(() => deactivateProjectPrompt(apiFetch, project.id, modelType), "systemPromptDeactivated")} type="button"><X size={16} />{t("systemDisable")}</button>
      <button className="action-button" disabled={busy || blank || length > PROMPT_LIMIT || draft === baseline} onClick={() => void act(() => saveProjectPrompt(apiFetch, project.id, modelType, { content: draft, is_active: prompt ? prompt.is_active : true }), "systemPromptSaved")} type="button">{busy ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}{t("systemPromptSaveVersion")}</button>
    </div> : null}
    {prompt?.versions.length ? <details className="project-prompt-versions"><summary>{t("systemPromptVersionHistory")}</summary>
      <ul>{prompt.versions.map((version) => <li key={version.id}><button className="text-link" onClick={() => edit(version.content)} type="button">{format("systemVersionValue", { version: version.version_number })}</button> · {formatDateMinute(version.created_at, locale)} · {t(version.is_active ? "systemEnabled" : "systemDisabled")}</li>)}</ul>
    </details> : null}
    <PromptWorkbench apiFetch={apiFetch} canTrial={canEdit} draft={draft} draftScope="project" format={format} modelType={modelType} projectId={project.id} t={t} />
  </div>;
}
