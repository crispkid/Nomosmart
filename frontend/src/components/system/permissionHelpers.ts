import type { PermissionMatrixResponse } from "@/lib/api";
import type { RoleRow } from "@/lib/systemManagement";

/** Permission matrix definitions and role list types for system management (OPT424-038). */
export const permissionMenuRows = [
  { key: "Menu.KnowledgeProjects", group: "general", moduleName: "Menu", functionName: "KnowledgeProjects", labelKey: "systemMenuKnowledgeProjects", descriptionKey: "systemMenuKnowledgeProjectsHelp", actions: ["view", "create"] },
  { key: "Menu.Reports", group: "general", moduleName: "Menu", functionName: "Reports", labelKey: "systemMenuReports", descriptionKey: "systemMenuReportsHelp", actions: ["view"] },
  // CHG-513 SYSPERM513-007: all-project report scope, formerly implied by system management.
  { key: "Report.AllProjects", group: "general", moduleName: "Report", functionName: "AllProjects", labelKey: "systemReportAllProjects", descriptionKey: "systemReportAllProjectsHelp", actions: ["view"] },
  { key: "Report.ModelReport", group: "general", moduleName: "Report", functionName: "ModelReport", labelKey: "systemReportModelReport", descriptionKey: "systemReportModelReportHelp", actions: ["view"] },
  { key: "Project.ProjectArchive", group: "general", moduleName: "Project", functionName: "ProjectArchive", labelKey: "systemProjectArchive", descriptionKey: "systemProjectArchiveHelp", actions: ["execute"] },
  // CHG-467 REVROUTE467-008: independent; no other permission implies it.
  { key: "Approval.ApprovalAdministration", group: "general", moduleName: "Approval", functionName: "ApprovalAdministration", labelKey: "systemApprovalAdministration", descriptionKey: "systemApprovalAdministrationHelp", actions: ["execute"] },
  // CHG-513 SYSPERM513-001: one row per system management settings area.
  { key: "System.People", group: "system", moduleName: "System", functionName: "People", labelKey: "systemAreaPeople", descriptionKey: "systemAreaPeopleHelp", actions: ["view", "create", "edit", "delete"] },
  { key: "System.Identity", group: "system", moduleName: "System", functionName: "Identity", labelKey: "systemAreaIdentity", descriptionKey: "systemAreaIdentityHelp", actions: ["view", "edit"] },
  { key: "System.AI", group: "system", moduleName: "System", functionName: "AI", labelKey: "systemAreaAI", descriptionKey: "systemAreaAIHelp", actions: ["view", "create", "edit", "delete"] },
  { key: "System.Documents", group: "system", moduleName: "System", functionName: "Documents", labelKey: "systemAreaDocuments", descriptionKey: "systemAreaDocumentsHelp", actions: ["view", "edit"] },
  { key: "System.QuestionAnswering", group: "system", moduleName: "System", functionName: "QuestionAnswering", labelKey: "systemAreaQuestionAnswering", descriptionKey: "systemAreaQuestionAnsweringHelp", actions: ["view", "edit"] },
  { key: "System.ProjectSettings", group: "system", moduleName: "System", functionName: "ProjectSettings", labelKey: "systemAreaProjectSettings", descriptionKey: "systemAreaProjectSettingsHelp", actions: ["view", "edit"] },
  { key: "System.Approvals", group: "system", moduleName: "System", functionName: "Approvals", labelKey: "systemAreaApprovals", descriptionKey: "systemAreaApprovalsHelp", actions: ["view", "edit"] },
  { key: "System.ApiKeys", group: "system", moduleName: "System", functionName: "ApiKeys", labelKey: "systemAreaApiKeys", descriptionKey: "systemAreaApiKeysHelp", actions: ["view", "create", "edit", "delete"] },
  { key: "System.General", group: "system", moduleName: "System", functionName: "General", labelKey: "systemAreaGeneral", descriptionKey: "systemAreaGeneralHelp", actions: ["view", "edit"] },
  { key: "System.Status", group: "system", moduleName: "System", functionName: "Status", labelKey: "systemAreaStatus", descriptionKey: "systemAreaStatusHelp", actions: ["view"] },
  // CHG-514 D514-07: project role templates are their own settings area and permission row.
  { key: "System.ProjectRoles", group: "system", moduleName: "System", functionName: "ProjectRoles", labelKey: "systemAreaProjectRoles", descriptionKey: "systemAreaProjectRolesHelp", actions: ["view", "create", "edit", "delete"] },
] as const;

export const permissionGroupLabels = { general: "systemPermissionGroupGeneral", system: "systemPermissionGroupSystem" } as const;

export type PermissionAction = "view" | "create" | "edit" | "delete" | "execute";

export function permissionActionEnabled(row: (typeof permissionMenuRows)[number], action: PermissionAction) {
  return (row.actions as readonly PermissionAction[]).includes(action);
}

export type PermissionState = Record<string, Record<PermissionAction, boolean>>;

export type RoleStatusFilter = "all" | "enabled" | "disabled";

export type GroupMappingRow = { groupId: string; roleId: string; group: string; source: string; role: string; members: number | null };

export function emptyPermissionState(): PermissionState {
  return Object.fromEntries(permissionMenuRows.map((row) => [row.key, { view: false, create: false, edit: false, delete: false, execute: false }]));
}

export function permissionStateFromResponse(response: PermissionMatrixResponse): PermissionState {
  const state = emptyPermissionState();
  for (const permission of response.permissions) {
    const key = `${permission.module_name}.${permission.function_name}`;
    state[key] = { view: permission.can_view, create: permission.can_create, edit: permission.can_edit, delete: permission.can_delete, execute: permission.can_execute };
  }
  return state;
}

export function permissionPayload(role: RoleRow, state: PermissionState): PermissionMatrixResponse {
  return {
    lock_version: role.lockVersion,
    permissions: permissionMenuRows.map((row) => {
      const value = state[row.key] ?? emptyPermissionState()[row.key];
      const actionSet = new Set<PermissionAction>(row.actions);
      return { module_name: row.moduleName, function_name: row.functionName, can_view: actionSet.has("view") && value.view, can_create: actionSet.has("create") && value.create, can_edit: actionSet.has("edit") && value.edit, can_delete: actionSet.has("delete") && value.delete, can_execute: actionSet.has("execute") && value.execute };
    })
  };
}
