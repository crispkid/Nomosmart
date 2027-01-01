"use client";

import { useCallback, useState } from "react";
import { Eye, FlaskConical, Lock, LoaderCircle } from "lucide-react";
import { DropdownSelect } from "@/components/DropdownSelect";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import {
  listProjectsPage, previewProjectPrompt, previewSystemPrompt, trialProjectPrompt, trialSystemPrompt,
  type ApiFetch, type PromptDraftScope, type PromptModelType, type PromptPreviewResponse, type PromptTrialResponse
} from "@/lib/api";
import type { TranslationKey } from "@/lib/i18nClient";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { PROMPT_LIMIT, promptLength } from "@/lib/promptLength";
import { useReadResource } from "@/lib/useReadResource";

const SOURCE_LABEL: Record<string, TranslationKey> = {
  builtin_role: "promptLayerBuiltinRole", global: "promptLayerGlobal", model: "promptLayerModel",
  project: "promptLayerProject", locked_rules: "promptLayerLockedRules",
};

/**
 * CHG-510 PRMT510-005/006: preview the full prompt a model receives (the unsaved draft replaces its layer) and,
 * for editors, try the draft once against the real model. A trial writes no chat record or tags.
 */
export function PromptWorkbench({ apiFetch, modelType, draftScope, draft, modelId, projectId, canTrial, t, format }: {
  apiFetch: ApiFetch; modelType: PromptModelType; draftScope: PromptDraftScope; draft: string;
  modelId?: string | null; projectId?: string | null;
  canTrial: boolean;
  t: (key: TranslationKey) => string; format: (key: TranslationKey, params: Record<string, string | number>) => string;
}) {
  const [preview, setPreview] = useState<PromptPreviewResponse | null>(null);
  const [trial, setTrial] = useState<PromptTrialResponse | null>(null);
  const [busy, setBusy] = useState<"preview" | "trial" | null>(null);
  const [error, setError] = useState("");
  const [question, setQuestion] = useState("");
  const [text, setText] = useState("");
  const [answer, setAnswer] = useState("");
  const [expected, setExpected] = useState("");
  const inProject = draftScope === "project";
  const tooLong = promptLength(draft) > PROMPT_LIMIT;
  // A Chat trial of a global or model draft searches one project the user can see.
  const needsProject = canTrial && modelType === "Chat" && !inProject;
  const readProjects = useCallback((signal: AbortSignal) => listProjectsPage(apiFetch, { limit: 100, sort: "name_asc", signal }), [apiFetch]);
  const projectsRead = useReadResource(readProjects, "prompt-trial-projects", needsProject, { keepData: true });
  const trialProjectOptions = projectsRead.data?.items ?? [];
  const [chosenProject, setTrialProject] = useState("");
  const trialProject = chosenProject || trialProjectOptions[0]?.id || "";
  const base = { model_type: modelType, model_id: modelId ?? null, draft_scope: draftScope, draft_content: draft };

  async function runPreview() {
    setBusy("preview"); setError("");
    try {
      setPreview(inProject && projectId ? await previewProjectPrompt(apiFetch, projectId, base) : await previewSystemPrompt(apiFetch, base));
    } catch (caught) { setError(operationalErrorMessage(caught, t, format, "apiGenericError")); }
    finally { setBusy(null); }
  }

  async function runTrial() {
    setBusy("trial"); setError(""); setTrial(null);
    const input = { question: question || null, text: text || null, answer: answer || null, expected_answer: expected || null };
    try {
      setTrial(inProject && projectId
        ? await trialProjectPrompt(apiFetch, projectId, { ...base, ...input })
        : await trialSystemPrompt(apiFetch, { ...base, ...input, project_id: modelType === "Chat" ? trialProject || null : null }));
    } catch (caught) { setError(operationalErrorMessage(caught, t, format, "apiGenericError")); }
    finally { setBusy(null); }
  }

  const trialReady = modelType === "Tagging" ? Boolean(text.trim()) : Boolean(question.trim()) && (modelType !== "Chat" || inProject || Boolean(trialProject));
  return <div className="prompt-workbench">
    {error ? <FeedbackMessage tone="error">{error}</FeedbackMessage> : null}
    <div className="prompt-workbench-actions">
      <button className="action-button secondary" disabled={busy !== null || tooLong} onClick={() => void runPreview()} type="button">{busy === "preview" ? <LoaderCircle className="spin" size={16} /> : <Eye size={16} />}{t("promptPreview")}</button>
    </div>
    {preview ? <section className="prompt-preview" aria-label={t("promptPreview")}>
      <p className="field-note">{format("promptPreviewSummary", { model: preview.model_name ?? t("promptPreviewNoModel"), count: preview.content_length })}</p>
      <ol>{preview.layers.map((layer) => <li key={`${layer.source}-${layer.order}`} className={layer.is_draft ? "prompt-preview-layer draft" : "prompt-preview-layer"}>
        <div className="prompt-preview-layer-head"><strong>{t(SOURCE_LABEL[layer.source] ?? "promptLayerGlobal")}</strong>
          {!layer.editable ? <small><Lock aria-hidden="true" size={16} />{t("promptLayerFixed")}</small> : null}
          {layer.is_draft ? <small>{t("promptLayerDraft")}</small> : null}</div>
        <pre>{layer.content}</pre>
      </li>)}</ol>
    </section> : null}
    {canTrial ? <section className="prompt-trial" aria-label={t("promptTrial")}>
      <h4><FlaskConical aria-hidden="true" size={16} />{t("promptTrial")}</h4>
      <p className="field-note">{t("promptTrialHelp")}</p>
      {modelType === "Chat" && !inProject ? <label className="field-stack"><span>{t("promptTrialProject")}</span>
        <DropdownSelect value={trialProject} onChange={(event) => setTrialProject(event.target.value)}>
          {trialProjectOptions.length ? trialProjectOptions.map((item) => <option key={item.id} value={item.id}>{item.name}</option>) : <option value="">{t("promptTrialNoProject")}</option>}
        </DropdownSelect></label> : null}
      {modelType === "Tagging" ? <label className="field-stack"><span>{t("promptTrialText")}</span><textarea maxLength={12000} rows={4} value={text} onChange={(event) => setText(event.target.value)} /></label>
        : <label className="field-stack"><span>{t("promptTrialQuestion")}</span><textarea maxLength={4000} rows={2} value={question} onChange={(event) => setQuestion(event.target.value)} /></label>}
      {modelType === "Judge" ? <>
        <label className="field-stack"><span>{t("promptTrialAnswer")}</span><textarea maxLength={8000} rows={3} value={answer} onChange={(event) => setAnswer(event.target.value)} /></label>
        <label className="field-stack"><span>{t("promptTrialExpected")}</span><textarea maxLength={8000} rows={2} value={expected} onChange={(event) => setExpected(event.target.value)} /></label>
      </> : null}
      <div className="prompt-workbench-actions"><button className="action-button" disabled={busy !== null || tooLong || !trialReady} onClick={() => void runTrial()} type="button">{busy === "trial" ? <LoaderCircle className="spin" size={16} /> : <FlaskConical size={16} />}{t("promptTrialRun")}</button></div>
      {trial ? <div className="prompt-trial-result" role="status">
        <small>{format("promptTrialModel", { model: trial.model_name })}</small>
        {trial.answer !== null ? <p>{trial.answer}</p> : null}
        {trial.citations.length ? <ol className="prompt-trial-citations">{trial.citations.map((citation, index) => <li key={`${citation.chunk_id}-${index}`}>[{index + 1}] {citation.title ?? citation.document_id}</li>)}</ol> : null}
        {modelType === "Tagging" ? <p>{trial.tags.length ? trial.tags.join(t("listSeparator")) : t("promptTrialNoTags")}</p> : null}
        {modelType === "Judge" ? <p>{format("promptTrialScore", { score: trial.score ?? "-" })} · {trial.reason}</p> : null}
      </div> : null}
    </section> : null}
  </div>;
}
