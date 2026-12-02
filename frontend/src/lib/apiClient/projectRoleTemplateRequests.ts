// CHG-514: project role templates (PROLE514-001..007).
import { apiJson, type ApiFetch } from "./core";

/** Project operations a template switches on, in display order (PROLE514-001). */
export const projectOperations = [
  "upload", "update_source", "extract", "edit_content", "references", "submit_review",
  "manage_documents", "validation_questions", "chat_test", "view_graph"
] as const;
export type ProjectOperation = (typeof projectOperations)[number];

export type ProjectRoleTemplate = {
  id: string;
  name: string;
  description: string | null;
  operations: ProjectOperation[];
  builtin_key: "editor" | "viewer" | null;
  is_active: boolean;
  lock_version: number;
  member_count: number;
  project_count: number;
  created_at: string;
  updated_at: string;
};

export type ProjectRoleTemplateInput = { name: string; description?: string | null; operations: ProjectOperation[] };
export type ProjectRoleTemplateUpdate = Partial<ProjectRoleTemplateInput> & { lock_version: number; is_active?: boolean };

const JSON_HEADERS = { "content-type": "application/json" };

export function listProjectRoleTemplates(apiFetch: ApiFetch, options: { includeInactive?: boolean; signal?: AbortSignal } = {}) {
  const query = options.includeInactive === false ? "?include_inactive=false" : "";
  return apiJson<ProjectRoleTemplate[]>(apiFetch, `/project-role-templates${query}`, { signal: options.signal });
}

export function createProjectRoleTemplate(apiFetch: ApiFetch, payload: ProjectRoleTemplateInput) {
  return apiJson<ProjectRoleTemplate>(apiFetch, "/project-role-templates", { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(payload) });
}

export function updateProjectRoleTemplate(apiFetch: ApiFetch, id: string, payload: ProjectRoleTemplateUpdate) {
  return apiJson<ProjectRoleTemplate>(apiFetch, `/project-role-templates/${id}`, { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(payload) });
}

export function deleteProjectRoleTemplate(apiFetch: ApiFetch, template: ProjectRoleTemplate) {
  const query = new URLSearchParams({ lock_version: String(template.lock_version), confirmation_name: template.name });
  return apiJson<ProjectRoleTemplate>(apiFetch, `/project-role-templates/${template.id}?${query}`, { method: "DELETE" });
}

/** A member class follows its template: any write operation makes an editor-class member (D514-03). */
export function memberClassFor(operations: readonly ProjectOperation[]): "editor" | "viewer" {
  return operations.every(operation => operation === "chat_test" || operation === "view_graph") ? "viewer" : "editor";
}
