"use client";

import { useCallback, useState } from "react";
import { Copy, LoaderCircle, Lock, Pencil, Plus, Power, RefreshCw, Trash2, X } from "lucide-react";
import { DataTable } from "@/components/DataTable";
import { FeedbackMessage } from "@/components/FeedbackMessage";
import { Modal } from "@/components/Modal";
import { SettingsCard } from "@/components/SettingsCard";
import { useAuth } from "@/components/AuthProvider";
import {
  createProjectRoleTemplate, deleteProjectRoleTemplate, listProjectRoleTemplates, projectOperations, updateProjectRoleTemplate,
  type ProjectOperation, type ProjectRoleTemplate
} from "@/lib/api";
import { useI18n } from "@/lib/i18nClient";
import type { TranslationKey } from "@/lib/i18n";
import { formatCount } from "@/lib/numberFormat";
import { operationalErrorMessage } from "@/lib/operationalMessages";
import { useReadResource } from "@/lib/useReadResource";

/** i18n label and help key for each project operation (CHG-514 PROLE514-001). */
export const operationLabelKeys: Record<ProjectOperation, TranslationKey> = {
  upload: "projectOperationUpload", update_source: "projectOperationUpdateSource", extract: "projectOperationExtract",
  edit_content: "projectOperationEditContent", references: "projectOperationReferences", submit_review: "projectOperationSubmitReview",
  manage_documents: "projectOperationManageDocuments", validation_questions: "projectOperationValidationQuestions",
  chat_test: "projectOperationChatTest", view_graph: "projectOperationViewGraph"
};

/** Built-in templates show their translated name; custom ones show what the administrator typed. */
export function templateName(template: Pick<ProjectRoleTemplate, "name" | "builtin_key">, t: (key: TranslationKey) => string) {
  return template.builtin_key === "editor" ? t("projectRoleEditor") : template.builtin_key === "viewer" ? t("projectRoleViewer") : template.name;
}

type Draft = { mode: "create" | "edit"; template: ProjectRoleTemplate | null; name: string; description: string; operations: ProjectOperation[] };

/**
 * CHG-514 PROLE514-002/006/007: System Management lists, creates, copies, edits, disables and deletes project role
 * templates. Built-in templates are read-only and can be copied; a template in use cannot be deleted.
 */
export function ProjectRoleTemplatesPanel() {
  const { apiFetch, can } = useAuth();
  const { t, format } = useI18n();
  const allowed = can("System", "ProjectRoles", "view");
  const canCreate = can("System", "ProjectRoles", "create");
  const canEdit = can("System", "ProjectRoles", "edit");
  const canDelete = can("System", "ProjectRoles", "delete");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [removing, setRemoving] = useState<ProjectRoleTemplate | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const read = useCallback((signal: AbortSignal) => listProjectRoleTemplates(apiFetch, { signal }), [apiFetch]);
  const templates = useReadResource<ProjectRoleTemplate[]>(read, "project-role-templates", allowed, { keepData: true });
  if (!allowed) return null;
  const rows = templates.data ?? [];

  async function toggle(template: ProjectRoleTemplate) {
    setBusyId(template.id); setError(""); setNotice("");
    try {
      await updateProjectRoleTemplate(apiFetch, template.id, { lock_version: template.lock_version, is_active: !template.is_active });
      setNotice(format(template.is_active ? "projectRoleTemplateDisabled" : "projectRoleTemplateEnabled", { name: template.name }));
      templates.reload();
    } catch (failure) { setError(operationalErrorMessage(failure, t, format, "apiGenericError")); }
    finally { setBusyId(null); }
  }

  const open = (mode: Draft["mode"], template: ProjectRoleTemplate | null) => {
    setError(""); setNotice("");
    setDraft({
      mode, template: mode === "edit" ? template : null,
      name: mode === "edit" && template ? template.name : template ? format("projectRoleTemplateCopyName", { name: templateName(template, t) }) : "",
      description: template?.description && !template.builtin_key ? template.description : "",
      operations: template ? [...template.operations] : ["chat_test", "view_graph"],
    });
  };

  return <SettingsCard panel="project-role-templates" title={t("projectRoleTemplatesTitle")} description={t("projectRoleTemplatesHelp")}>
    <div className="project-role-toolbar">
      {canCreate ? <button className="action-button" type="button" onClick={() => open("create", null)}><Plus size={16} />{t("projectRoleTemplateCreate")}</button> : null}
      <button className="action-button secondary" type="button" onClick={() => templates.reload()}><RefreshCw size={16} />{t("refresh")}</button>
    </div>
    {notice ? <FeedbackMessage tone="success">{notice}</FeedbackMessage> : null}
    {error ? <FeedbackMessage tone="error">{error}</FeedbackMessage> : null}
    {templates.status === "error" ? <FeedbackMessage tone="error">{operationalErrorMessage(templates.error, t, format, "apiGenericError")}</FeedbackMessage> : null}
    {rows.length ? <DataTable rows={rows} rowKey={row => row.id} wrapClassName="project-role-table" columns={[
      { key: "name", header: t("projectRoleTemplateName"), rowHeader: true, cell: row => <>
        <strong>{templateName(row, t)}</strong>
        {row.builtin_key ? <span className="project-role-badge"><Lock size={12} aria-hidden="true" />{t("projectRoleTemplateBuiltin")}</span> : null}
        {!row.is_active ? <span className="project-role-badge muted">{t("systemDisabled")}</span> : null}
        {row.description && !row.builtin_key ? <small>{row.description}</small> : null}
      </> },
      { key: "operations", header: t("projectRoleTemplateOperations"), cell: row => <ul className="project-role-operations">
        {row.operations.map(operation => <li key={operation}>{t(operationLabelKeys[operation])}</li>)}</ul> },
      { key: "usage", header: t("projectRoleTemplateUsage"), cell: row => format("projectRoleTemplateUsageValue", { members: formatCount(row.member_count), projects: formatCount(row.project_count) }) },
      { key: "actions", headerLabel: t("systemActionsColumn"), className: "approval-administration-nowrap", cell: row => <div className="project-role-actions">
        {canCreate ? <button className="icon-text-button" type="button" onClick={() => open("create", row)}><Copy size={15} />{t("projectRoleTemplateCopy")}</button> : null}
        {canEdit && !row.builtin_key ? <button className="icon-text-button" type="button" onClick={() => open("edit", row)}><Pencil size={15} />{t("systemEdit")}</button> : null}
        {canEdit && !row.builtin_key ? <button className="icon-text-button" type="button" disabled={busyId === row.id} onClick={() => void toggle(row)}><Power size={15} />{t(row.is_active ? "projectRoleTemplateDisable" : "projectRoleTemplateEnable")}</button> : null}
        {canDelete && !row.builtin_key ? <button className="icon-text-button danger" type="button" onClick={() => { setError(""); setNotice(""); setRemoving(row); }}><Trash2 size={15} />{t("delete")}</button> : null}
      </div> },
    ]} /> : templates.status === "loading" ? <p className="field-note">{t("loadingData")}</p> : <p className="field-note">{t("projectRoleTemplatesEmpty")}</p>}
    {draft ? <TemplateDialog draft={draft} onClose={() => setDraft(null)} onSaved={(message) => { setDraft(null); setNotice(message); templates.reload(); }} /> : null}
    {removing ? <DeleteDialog template={removing} onClose={() => setRemoving(null)} onDeleted={(message) => { setRemoving(null); setNotice(message); templates.reload(); }} /> : null}
  </SettingsCard>;
}

function TemplateDialog({ draft: initial, onClose, onSaved }: { draft: Draft; onClose: () => void; onSaved: (message: string) => void }) {
  const { apiFetch } = useAuth();
  const { t, format } = useI18n();
  const [draft, setDraft] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const toggle = (operation: ProjectOperation) => setDraft(current => ({ ...current, operations: current.operations.includes(operation)
    ? current.operations.filter(item => item !== operation) : [...current.operations, operation] }));

  async function submit() {
    if (busy || !draft.name.trim() || !draft.operations.length) return;
    setBusy(true); setError("");
    const operations = projectOperations.filter(operation => draft.operations.includes(operation));
    try {
      if (draft.mode === "edit" && draft.template) {
        await updateProjectRoleTemplate(apiFetch, draft.template.id, { lock_version: draft.template.lock_version, name: draft.name.trim(), description: draft.description.trim() || null, operations });
        onSaved(format("projectRoleTemplateSaved", { name: draft.name.trim() }));
      } else {
        await createProjectRoleTemplate(apiFetch, { name: draft.name.trim(), description: draft.description.trim() || null, operations });
        onSaved(format("projectRoleTemplateCreated", { name: draft.name.trim() }));
      }
    } catch (failure) { setError(operationalErrorMessage(failure, t, format, "apiGenericError")); }
    finally { setBusy(false); }
  }

  const close = () => { if (!busy) onClose(); };
  return <Modal aria-labelledby="project-role-template-title" className="modal-panel modal-compact" onBackdropMouseDown={close} onEscape={close}>
    <div className="modal-header"><div><h2 id="project-role-template-title">{t(draft.mode === "edit" ? "projectRoleTemplateEdit" : "projectRoleTemplateCreate")}</h2></div>
      <button aria-label={t("close")} className="icon-button" disabled={busy} onClick={onClose} type="button"><X size={18} /></button></div>
    {error ? <FeedbackMessage tone="error">{error}</FeedbackMessage> : null}
    <form className="project-role-form" onSubmit={event => { event.preventDefault(); void submit(); }}>
      <label className="field-stack"><span>{t("projectRoleTemplateName")}</span>
        <input maxLength={100} required value={draft.name} disabled={busy} onChange={event => setDraft(current => ({ ...current, name: event.target.value }))} /></label>
      <label className="field-stack"><span>{t("systemDescription")}</span>
        <textarea maxLength={1000} rows={2} value={draft.description} disabled={busy} onChange={event => setDraft(current => ({ ...current, description: event.target.value }))} /></label>
      <fieldset className="project-role-operation-checks">
        <legend>{t("projectRoleTemplateOperations")}</legend>
        {projectOperations.map(operation => <label key={operation}>
          <input type="checkbox" checked={draft.operations.includes(operation)} disabled={busy} onChange={() => toggle(operation)} />
          <span>{t(operationLabelKeys[operation])}</span></label>)}
      </fieldset>
      <p className="field-note">{t(draft.operations.length ? "projectRoleTemplateOwnerNote" : "projectRoleTemplateOperationsRequired")}</p>
      {draft.mode === "edit" && draft.template?.member_count ? <FeedbackMessage tone="info">{format("projectRoleTemplateEditImpact", { members: formatCount(draft.template.member_count), projects: formatCount(draft.template.project_count) })}</FeedbackMessage> : null}
      <div className="modal-actions"><button className="action-button secondary" disabled={busy} onClick={onClose} type="button">{t("cancel")}</button>
        <button className="action-button" disabled={busy || !draft.name.trim() || !draft.operations.length} type="submit">{busy ? <LoaderCircle className="spin" size={16} /> : null}{t("save")}</button></div>
    </form>
  </Modal>;
}

function DeleteDialog({ template, onClose, onDeleted }: { template: ProjectRoleTemplate; onClose: () => void; onDeleted: (message: string) => void }) {
  const { apiFetch } = useAuth();
  const { t, format } = useI18n();
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inUse = template.member_count > 0;

  async function submit() {
    if (busy || inUse || confirmation !== template.name) return;
    setBusy(true); setError("");
    try { await deleteProjectRoleTemplate(apiFetch, template); onDeleted(format("projectRoleTemplateDeleted", { name: template.name })); }
    catch (failure) { setError(operationalErrorMessage(failure, t, format, "apiGenericError")); }
    finally { setBusy(false); }
  }

  const close = () => { if (!busy) onClose(); };
  return <Modal role="alertdialog" aria-labelledby="project-role-delete-title" className="modal-panel modal-compact" onBackdropMouseDown={close} onEscape={close}>
    <div className="modal-header"><div><p className="eyebrow">{template.name}</p><h2 id="project-role-delete-title">{t("projectRoleTemplateDeleteTitle")}</h2></div>
      <button aria-label={t("close")} className="icon-button" disabled={busy} onClick={onClose} type="button"><X size={18} /></button></div>
    {error ? <FeedbackMessage tone="error">{error}</FeedbackMessage> : null}
    {inUse ? <FeedbackMessage tone="warning">{format("projectRoleTemplateInUse", { members: formatCount(template.member_count), projects: formatCount(template.project_count) })}</FeedbackMessage> : null}
    <form onSubmit={event => { event.preventDefault(); void submit(); }}>
      <p className="field-note">{t("projectRoleTemplateDeleteHelp")}</p>
      <label className="field-stack"><span>{format("projectRoleTemplateDeleteConfirm", { name: template.name })}</span>
        <input value={confirmation} disabled={busy || inUse} onChange={event => setConfirmation(event.target.value)} /></label>
      <div className="modal-actions"><button className="action-button secondary" disabled={busy} onClick={onClose} type="button">{t("cancel")}</button>
        <button className="action-button danger" disabled={busy || inUse || confirmation !== template.name} type="submit"><Trash2 size={16} />{t("delete")}</button></div>
    </form>
  </Modal>;
}
