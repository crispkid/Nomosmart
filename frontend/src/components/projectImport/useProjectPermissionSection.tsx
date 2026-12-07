"use client";

import { FeedbackMessage } from "@/components/FeedbackMessage";
import { useCallback, useState } from "react";
import { AlertTriangle, Clock3, ShieldCheck, Trash2, UserPlus, UserRoundCog, X } from "lucide-react";
import { ProjectMemberAutocomplete } from "@/components/ProjectMemberAutocomplete";
import { ProjectMemberRoleSelector } from "@/components/ProjectMemberRoleSelector";
import { getProject, listProjectMembers, listProjectRoleTemplates, removeProjectMember, replaceProjectMember, searchProjectMemberCandidates, type ApiError, type ProjectMemberCandidate, type ProjectMemberResponse, type ProjectRoleTemplate } from "@/lib/api";
import { templateName } from "@/components/system/ProjectRoleTemplatesPanel";
import { formatPersonName } from "@/lib/personName";
import { formatList } from "@/lib/listFormat";
import { availableProjectMemberCandidates, projectMemberOwnerProtection, settleProjectMemberBatch } from "@/lib/projectPermissions";
import { useDebouncedProjectMemberCandidateSearch } from "@/lib/useDebouncedProjectMemberCandidateSearch";
import { projectMemberRoles, type ProjectMemberRole, projectImportErrorMessage } from "@/components/projectImport/importDocumentModel";
import type { ImportPageDeps } from "./pageDeps";

type ProjectPermissionStateDeps = Pick<ImportPageDeps, "apiFetch" | "canManageProjectPermissions" | "params" | "t">;
/** Page dependencies shared with the project permission actions. */
type ProjectPermissionDeps = Pick<ImportPageDeps, "apiFetch" | "canManageProjectPermissions" | "currentUser" | "params" | "project" | "setProject" | "setProjectAccess">;

type ProjectPermissionState = ReturnType<typeof useProjectPermissionState>;

/** Project member permission state (split from the project import page, OPT424-038). */
export function useProjectPermissionState(deps: ProjectPermissionStateDeps) {
  const { apiFetch, canManageProjectPermissions, params, t } = deps;
  const [permissionPanelOpen, setPermissionPanelOpen] = useState(false);
  const [projectMembers, setProjectMembers] = useState<ProjectMemberResponse[]>([]);
  const [permissionQuery, setPermissionQuery] = useState("");
  const [pendingPermissionUsers, setPendingPermissionUsers] = useState<ProjectMemberCandidate[]>([]);
  const [activePermissionRole, setActivePermissionRole] = useState<ProjectMemberRole>("owner");
  const [permissionLoading, setPermissionLoading] = useState(false);
  const [permissionError, setPermissionError] = useState<ApiError | Error | null>(null);
  const [permissionSavingUserId, setPermissionSavingUserId] = useState<string | null>(null);
  const [permissionRemovingUserId, setPermissionRemovingUserId] = useState<string | null>(null);
  // CHG-514 PROLE514-003: active role templates a non-Owner member can be given ("" = the built-in one of the tab).
  const [roleTemplates, setRoleTemplates] = useState<ProjectRoleTemplate[]>([]);
  const [pendingTemplateId, setPendingTemplateId] = useState("");
  // CHG-538 UIFIX538-004: who the last batch added, and why each refused person stays pending.
  const [permissionBatchResult, setPermissionBatchResult] = useState<{ added: ProjectMemberCandidate[]; failures: Record<string, ApiError | Error> } | null>(null);
  const permissionRoleLabel = (role: ProjectMemberRole) => t(projectMemberRoles.find((item) => item.id === role)?.labelKey ?? "projectRoleViewer");
  const membersForActiveRole = projectMembers.filter((member) => member.roles.includes(activePermissionRole));
  const searchPermissionCandidates = useCallback(
    (query: string, signal: AbortSignal) => searchProjectMemberCandidates(apiFetch, params.id, query, signal),
    [apiFetch, params.id],
  );
  const permissionCandidateSearch = useDebouncedProjectMemberCandidateSearch({
    enabled: permissionPanelOpen && canManageProjectPermissions,
    query: permissionQuery,
    search: searchPermissionCandidates,
  });
  const permissionUsers = permissionCandidateSearch.result?.items ?? [];
  const filteredPermissionUsers = availableProjectMemberCandidates(
    permissionUsers,
    projectMembers,
    new Set(pendingPermissionUsers.map((user) => user.id)),
  );
  const permissionSearchMessage = permissionCandidateSearch.phase === "waiting" || permissionCandidateSearch.phase === "loading"
    ? t("projectImportPermissionSearchLoading")
    : permissionCandidateSearch.phase === "error"
      ? t("projectImportPermissionSearchFailed")
      : permissionCandidateSearch.phase === "ready" && !filteredPermissionUsers.length
        ? permissionUsers.length
          ? t("projectImportPermissionSearchNoAdditionalRole")
          : (permissionCandidateSearch.result?.ineligible_match_count ?? 0) > 0
            ? t("projectImportPermissionSearchMissingAccess")
            : t("projectImportPermissionSearchNoResults")
        : "";
  return { permissionBatchResult, setPermissionBatchResult, roleTemplates, setRoleTemplates, pendingTemplateId, setPendingTemplateId, permissionPanelOpen, setPermissionPanelOpen, projectMembers, setProjectMembers, permissionQuery, setPermissionQuery, pendingPermissionUsers, setPendingPermissionUsers, activePermissionRole, setActivePermissionRole, permissionLoading, setPermissionLoading, permissionError, setPermissionError, permissionSavingUserId, setPermissionSavingUserId, permissionRemovingUserId, setPermissionRemovingUserId, permissionRoleLabel, membersForActiveRole, searchPermissionCandidates, permissionCandidateSearch, permissionUsers, filteredPermissionUsers, permissionSearchMessage };
}

/** Project member permission actions, created each render once workspace dependencies exist. */
export function createProjectPermissionActions(state: ProjectPermissionState, deps: ProjectPermissionDeps) {
  const { setPermissionBatchResult, setRoleTemplates, pendingTemplateId, setPendingTemplateId, setPermissionPanelOpen, projectMembers, setProjectMembers, setPermissionQuery, pendingPermissionUsers, setPendingPermissionUsers, activePermissionRole, setActivePermissionRole, setPermissionLoading, setPermissionError, permissionSavingUserId, setPermissionSavingUserId, permissionRemovingUserId, setPermissionRemovingUserId } = state;

  async function loadProjectPermissions() {
    const { apiFetch, params, setProject, setProjectAccess } = deps;
    setPermissionLoading(true);
    setPermissionError(null);
    try {
      const [members, freshProject, templates] = await Promise.all([listProjectMembers(apiFetch, params.id), getProject(apiFetch, params.id),
        listProjectRoleTemplates(apiFetch, { includeInactive: false }).catch(() => [] as ProjectRoleTemplate[])]);
      setProjectMembers(members);
      setRoleTemplates(templates);
      setProject(freshProject);
      setProjectAccess("granted");
    } catch (error) {
      setPermissionError(error as ApiError | Error);
      if ((error as ApiError).status === 401 || (error as ApiError).status === 403) setProjectAccess("denied");
    } finally {
      setPermissionLoading(false);
    }
  }

  function openPermissionPanel() {
    const { canManageProjectPermissions } = deps;
    if (!canManageProjectPermissions) return;
    setPermissionPanelOpen(true);
    setPermissionQuery("");
    setPendingPermissionUsers([]);
    setPermissionBatchResult(null);
    setPendingTemplateId("");
    setActivePermissionRole("owner");
    void loadProjectPermissions();
  }

  async function saveProjectMemberTemplate(userId: string, templateId: string) {
    const { apiFetch, canManageProjectPermissions, params, project, setProject } = deps;
    if (!project || !canManageProjectPermissions || permissionSavingUserId || permissionRemovingUserId || !templateId) return;
    setPermissionSavingUserId(userId);
    setPermissionError(null);
    try {
      // The backend decides the member's editor/viewer class from the template (CHG-514 D514-03).
      const members = await replaceProjectMember(apiFetch, params.id, userId, { roles: ["editor"], role_template_id: templateId, lock_version: project.lock_version });
      setProjectMembers(members);
      setProject(await getProject(apiFetch, params.id));
    } catch (error) {
      setPermissionError(error as ApiError | Error);
    } finally {
      setPermissionSavingUserId(null);
    }
  }

  async function saveProjectMemberRole(userId: string, role: ProjectMemberRole) {
    const { apiFetch, canManageProjectPermissions, currentUser, params, project, setProject } = deps;
    if (!project || !canManageProjectPermissions || permissionSavingUserId || permissionRemovingUserId) return;
    const member = projectMembers.find((row) => row.user_id === userId);
    if (member && projectMemberOwnerProtection(member, projectMembers, currentUser?.user_id)) return;
    setPermissionSavingUserId(userId);
    setPermissionError(null);
    try {
      const members = await replaceProjectMember(apiFetch, params.id, userId, { roles: [role], lock_version: project.lock_version });
      const freshProject = await getProject(apiFetch, params.id);
      setProjectMembers(members);
      setProject(freshProject);
    } catch (error) {
      setPermissionError(error as ApiError | Error);
    } finally {
      setPermissionSavingUserId(null);
    }
  }

  function stagePermissionCandidate(user: ProjectMemberCandidate) {
    setPendingPermissionUsers((current) => current.some((item) => item.id === user.id) ? current : [...current, user]);
    setPermissionQuery("");
  }

  // CHG-538 UIFIX538-004: every pending person is tried once; a refusal does not stop the others. Added people leave
  // the pending list and are reported; refused people stay with their reason, so a retry sends only them.
  async function commitPendingPermissionCandidates() {
    const { apiFetch, canManageProjectPermissions, params, project, setProject } = deps;
    if (!project || !canManageProjectPermissions || permissionSavingUserId || permissionRemovingUserId || !pendingPermissionUsers.length) return;
    setPermissionSavingUserId("pending-members");
    setPermissionError(null);
    setPermissionBatchResult(null);
    const batch = pendingPermissionUsers;
    const outcomes = new Map<string, ApiError | Error | null>();
    let currentProject = project;
    let currentMembers = projectMembers;
    try {
      for (const user of batch) {
        if (currentMembers.some((member) => member.user_id === user.id)) { outcomes.set(user.id, null); continue; }
        try {
          currentMembers = await replaceProjectMember(apiFetch, params.id, user.id, activePermissionRole !== "owner" && pendingTemplateId
            ? { roles: ["editor"], role_template_id: pendingTemplateId, lock_version: currentProject.lock_version }
            : { roles: [activePermissionRole], lock_version: currentProject.lock_version });
          outcomes.set(user.id, null);
        } catch (error) {
          outcomes.set(user.id, error as ApiError | Error);
        }
        // The next request needs the project's current lock version, also after a refusal.
        currentProject = await getProject(apiFetch, params.id);
      }
    } catch (error) {
      setPermissionError(error as ApiError | Error);
    } finally {
      const { added, remaining, failures } = settleProjectMemberBatch(batch, outcomes);
      setProjectMembers(currentMembers);
      setProject(currentProject);
      setPendingPermissionUsers((current) => current.filter((user) => !added.some((item) => item.id === user.id)));
      setPermissionBatchResult({
        added,
        failures: Object.fromEntries([...failures].filter(([userId]) => remaining.some((user) => user.id === userId))) as Record<string, ApiError | Error>,
      });
      if (!remaining.length) setPermissionQuery("");
      setPermissionSavingUserId(null);
    }
  }

  async function removeProjectPermissionMember(userId: string) {
    const { apiFetch, canManageProjectPermissions, currentUser, params, project, setProject } = deps;
    if (!project || !canManageProjectPermissions || permissionSavingUserId || permissionRemovingUserId) return;
    const member = projectMembers.find((row) => row.user_id === userId);
    if (member && projectMemberOwnerProtection(member, projectMembers, currentUser?.user_id)) return;
    setPermissionRemovingUserId(userId);
    setPermissionError(null);
    try {
      const updated = await removeProjectMember(apiFetch, params.id, userId, project.lock_version);
      const members = await listProjectMembers(apiFetch, params.id);
      setProjectMembers(members);
      setProject(updated);
    } catch (error) {
      setPermissionError(error as ApiError | Error);
    } finally {
      setPermissionRemovingUserId(null);
    }
  }

  return { saveProjectMemberTemplate, loadProjectPermissions, openPermissionPanel, saveProjectMemberRole, stagePermissionCandidate, commitPendingPermissionCandidates, removeProjectPermissionMember };
}

type ProjectPermissionActions = ReturnType<typeof createProjectPermissionActions>;

/** Project member permission view (OPT424-038); CHG-495 M13 shows it as the project page members tab instead of a dialog. */
export function createProjectPermissionView(state: ProjectPermissionState, actions: ProjectPermissionActions, deps: Pick<ImportPageDeps, "canManageProjectPermissions" | "currentUser" | "format" | "locale" | "project" | "t">) {
  const { permissionBatchResult, roleTemplates, pendingTemplateId, setPendingTemplateId, projectMembers, permissionQuery, setPermissionQuery, pendingPermissionUsers, setPendingPermissionUsers, activePermissionRole, setActivePermissionRole, permissionLoading, permissionError, permissionSavingUserId, permissionRemovingUserId, permissionRoleLabel, membersForActiveRole, filteredPermissionUsers, permissionSearchMessage } = state;
  const { saveProjectMemberTemplate, loadProjectPermissions, saveProjectMemberRole, stagePermissionCandidate, commitPendingPermissionCandidates, removeProjectPermissionMember } = actions;

  function renderProjectPermissionPanel() {
    const { canManageProjectPermissions, currentUser, format, locale, project, t } = deps;
    return (
      (
      <section aria-labelledby="project-permissions-title" className="panel project-members-panel">
          <div className="panel-header project-members-header">
            <div>
              <h2 id="project-permissions-title">{t("projectImportPermissionManagement")}</h2>
              <p>{format("projectMembersSummary", { count: projectMembers.length, project: project?.name ?? t("projectImportFallbackProjectTitle") })}</p>
            </div>
          </div>
          {permissionError ? <FeedbackMessage tone="error"><strong>{projectImportErrorMessage(permissionError, t, format)}</strong><button className="text-link" onClick={loadProjectPermissions} type="button">{t("retry")}</button></FeedbackMessage> : null}
          {permissionLoading ? <div className="empty-state compact" role="status"><Clock3 size={24} /><p>{t("loadingData")}</p></div> : (
            <div className="project-permission-body">
              <section className="create-section project-permission-section">
                <div className="create-section-title"><UserRoundCog size={18} /><h3>{t("projectsOwnersAndMembers")}</h3></div>
                {!canManageProjectPermissions ? <div className="permission-note locked"><AlertTriangle size={16} /> {t("projectImportPermissionOwnerOnly")}</div> : null}
                <div className="member-search">
                  <ProjectMemberAutocomplete
                    candidates={filteredPermissionUsers}
                    disabled={!canManageProjectPermissions || Boolean(permissionSavingUserId || permissionRemovingUserId)}
                    id="project-permission-user-search"
                    label={t("projectsSearchUsers")}
                    locale={locale}
                    onQueryChange={setPermissionQuery}
                    onSelect={stagePermissionCandidate}
                    placeholder={t("projectsSearchUsersPlaceholder")}
                    statusMessage={permissionSearchMessage}
                    value={permissionQuery}
                  />
                  {activePermissionRole !== "owner" ? <label className="project-member-template"><span>{t("projectMemberTemplate")}</span>
                    <select disabled={!canManageProjectPermissions || Boolean(permissionSavingUserId || permissionRemovingUserId)} value={pendingTemplateId} onChange={(event) => setPendingTemplateId(event.target.value)}>
                      <option value="">{permissionRoleLabel(activePermissionRole)}</option>
                      {roleTemplates.filter((template) => !template.builtin_key).map((template) => <option key={template.id} value={template.id}>{template.name}</option>)}
                    </select></label> : null}
                  <button className="action-button secondary" disabled={!canManageProjectPermissions || !pendingPermissionUsers.length || Boolean(permissionSavingUserId || permissionRemovingUserId)} onClick={() => { void commitPendingPermissionCandidates(); }} type="button"><UserPlus size={16} /> {t("projectsAddMember")}</button>
                  {permissionBatchResult?.added.length ? <FeedbackMessage tone="success">{format("projectMembersBatchAdded", { names: formatList(permissionBatchResult.added.map((user) => formatPersonName(user, locale)), locale) })}</FeedbackMessage> : null}
                  {pendingPermissionUsers.some((user) => permissionBatchResult?.failures[user.id]) ? <FeedbackMessage tone="error">
                    <strong>{t("projectMembersBatchFailed")}</strong>
                    <ul>{pendingPermissionUsers.filter((user) => permissionBatchResult?.failures[user.id]).map((user) => <li key={user.id}>{format("projectMembersBatchFailedReason", { name: formatPersonName(user, locale), reason: projectImportErrorMessage(permissionBatchResult!.failures[user.id], t, format) })}</li>)}</ul>
                  </FeedbackMessage> : null}
                  {pendingPermissionUsers.length ? (
                    <div className="project-permission-selected-users">
                      {pendingPermissionUsers.map((user) => (
                        <span className="project-permission-selected-user" key={user.id}>
                          {formatPersonName(user, locale)}
                          <button aria-label={t("projectImportRemovePendingMember")} onClick={() => setPendingPermissionUsers((current) => current.filter((item) => item.id !== user.id))} type="button">
                            <X size={16} />
                          </button>
                        </span>
                      ))}
                    </div>
                  ) : null}
                </div>
                <div aria-label={t("projectsMemberRolesAria")} className="role-tabs" role="tablist">{projectMemberRoles.map((role) => <button aria-selected={activePermissionRole === role.id} className={activePermissionRole === role.id ? "role-tab active" : "role-tab"} key={role.id} onClick={() => { setPendingPermissionUsers([]); setActivePermissionRole(role.id); }} role="tab" type="button">{permissionRoleLabel(role.id)}<span>{projectMembers.filter((member) => member.roles.includes(role.id)).length}</span></button>)}</div>
                <div className="project-permission-member-list">
                  {membersForActiveRole.map((member) => {
                    const currentRole = member.roles.find((role): role is ProjectMemberRole => projectMemberRoles.some((item) => item.id === role));
                    if (!currentRole) return null;
                    const busy = permissionSavingUserId === member.user_id || permissionRemovingUserId === member.user_id;
                    const protection = projectMemberOwnerProtection(member, projectMembers, currentUser?.user_id);
                    const protectionId = protection ? `project-member-protection-${member.user_id}` : undefined;
                    return (
                      <article className={protection ? "project-permission-member protected" : "project-permission-member"} key={member.user_id}>
                        <div>
                          <strong>{formatPersonName(member, locale)}</strong>
                          <small>{member.email ?? member.user_id}</small>
                          {protection ? <span className="project-permission-protection-reason" id={protectionId}><ShieldCheck size={16} />{t(protection === "last_owner" ? "projectImportLastOwnerProtected" : "projectImportSelfOwnerProtected")}</span> : null}
                        </div>
                        <ProjectMemberRoleSelector
                          describedBy={protectionId}
                          disabled={!canManageProjectPermissions || busy || Boolean(protection)}
                          label={t("projectsMemberRolesAria")}
                          memberId={member.user_id}
                          onChange={(role) => { void saveProjectMemberRole(member.user_id, role); }}
                          options={projectMemberRoles.map((role) => ({ id: role.id, label: permissionRoleLabel(role.id) }))}
                          role={currentRole}
                        />
                        {currentRole !== "owner" ? <label className="project-member-template"><span>{t("projectMemberTemplate")}</span>
                          <select aria-describedby={protectionId} disabled={!canManageProjectPermissions || busy || Boolean(protection)} value={member.role_template_id ?? ""}
                            onChange={(event) => { void saveProjectMemberTemplate(member.user_id, event.target.value); }}>
                            {member.role_template_id && !roleTemplates.some((template) => template.id === member.role_template_id)
                              ? <option value={member.role_template_id}>{member.role_template_builtin_key ? permissionRoleLabel(member.role_template_builtin_key) : member.role_template_name ?? ""}</option> : null}
                            {roleTemplates.map((template) => <option key={template.id} value={template.id}>{templateName(template, t)}</option>)}
                          </select></label> : null}
                        {protection ? null : <button className="icon-button danger" disabled={!canManageProjectPermissions || busy} onClick={() => { void removeProjectPermissionMember(member.user_id); }} title={t("projectImportRemoveMember")} type="button" aria-label={t("projectImportRemoveMember")}><Trash2 size={18} /></button>}
                      </article>
                    );
                  })}
                  {!membersForActiveRole.length ? <div className="empty-state compact">{t("projectImportNoMembersInRole")}</div> : null}
                </div>
                <p className="field-note">{t("projectImportPermissionHelp")}</p>
              </section>
            </div>
          )}
        </section>
    )
    );
  }

  return { renderProjectPermissionPanel };
}
