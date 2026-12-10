export const systemTabIds = [
  "users",
  "roles",
  "permissions",
  "models",
  "prompts",
  "apiKeys",
  "identity",
  "status",
  "parameters"
] as const;

export type SystemTabId = (typeof systemTabIds)[number];
type IdentityReauthResult = "pending" | "success" | "cancelled" | "error";

const systemTabIdSet = new Set<string>(systemTabIds);
const identityReauthResultSet = new Set<string>(["pending", "success", "cancelled", "error"]);

function singleSearchParam(value: string | string[] | null | undefined): string | null {
  return typeof value === "string" ? value : null;
}

export function parseSystemTab(value: string | string[] | null | undefined): SystemTabId {
  const candidate = singleSearchParam(value);
  return candidate && systemTabIdSet.has(candidate) ? candidate as SystemTabId : "users";
}

export function parseIdentityReauthResult(
  value: string | string[] | null | undefined
): IdentityReauthResult | null {
  const candidate = singleSearchParam(value);
  return candidate && identityReauthResultSet.has(candidate)
    ? candidate as IdentityReauthResult
    : null;
}

// CHG-389: one workspace, section navigation and scroll targets (never a second tab row).
export const settingsSections = [
  { id: "people", labelKey: "settingsPeople", panels: ["users", "roles", "permissions"] },
  { id: "identity", labelKey: "settingsIdentity", panels: ["login", "directory", "credentials", "sync", "sync-history", "emergency"] },
  { id: "ai", labelKey: "settingsAI", panels: ["models", "prompts"] },
  { id: "documents", labelKey: "settingsDocuments", panels: ["upload", "retention", "ocr"] },
  { id: "question_answering", labelKey: "settingsQuestionAnswering", panels: ["routing", "expansion", "subquestions", "retrieval", "rerank"] },
  // CHG-486 PSET486-001: every project's settings, managed from System Management.
  { id: "projects", labelKey: "settingsProjectSettings", panels: ["project-settings", "embedding-change"] },
  // CHG-514 PROLE514-002 / D514-07: project role templates in their own section.
  { id: "projectRoles", labelKey: "settingsProjectRoles", panels: ["project-role-templates"] },
  // CHG-467 REVROUTE467-005/009: the Owner fallback switch and approval administration.
  { id: "approvals", labelKey: "settingsApprovals", panels: ["fallback", "administration"] },
  { id: "apiKeys", labelKey: "settingsApiKeys", panels: ["clients"] },
  { id: "general", labelKey: "settingsGeneral", panels: ["time", "drafts"] },
  { id: "status", labelKey: "settingsStatus", panels: ["runtime", "dependencies", "providers", "errors"] }
] as const;
type SettingsSection = (typeof settingsSections)[number]["id"];
/** CHG-513 SYSPERM513-001: the permission row (module "System") that governs each settings section. */
export const settingsSectionAreas: Record<SettingsSection, string> = {
  people: "People", identity: "Identity", ai: "AI", documents: "Documents", question_answering: "QuestionAnswering",
  projects: "ProjectSettings", projectRoles: "ProjectRoles", approvals: "Approvals", apiKeys: "ApiKeys", general: "General", status: "Status"
};
export type SettingsPosition = { section: SettingsSection; panel: string };
export const legacySettingsPositions: Record<SystemTabId, SettingsPosition> = {
  users: { section: "people", panel: "users" }, roles: { section: "people", panel: "roles" },
  permissions: { section: "people", panel: "permissions" }, models: { section: "ai", panel: "models" },
  prompts: { section: "ai", panel: "prompts" }, apiKeys: { section: "apiKeys", panel: "clients" },
  identity: { section: "identity", panel: "login" }, status: { section: "status", panel: "runtime" },
  parameters: { section: "general", panel: "time" }
};
export function parseSettingsPosition(query: Record<string, string | string[] | null | undefined>): SettingsPosition {
  // Authentication completion is processed by the existing identity flow first.
  if (query.tab === "identity" && typeof query.reauth === "string") return legacySettingsPositions.identity;
  const section = settingsSections.find(item => item.id === query.section);
  if (section) return { section: section.id, panel: typeof query.panel === "string" && (section.panels as readonly string[]).includes(query.panel) ? query.panel : section.panels[0] };
  return legacySettingsPositions[parseSystemTab(query.tab)];
}
export function settingsPositionUrl(currentUrl: string, position: SettingsPosition): string {
  const url = new URL(currentUrl, "http://nomosmart.local");
  const query = new URLSearchParams({ section: position.section, panel: position.panel });
  // No field values, free return URL, search terms or auth data in setting links.
  return `${url.pathname}?${query}`;
}
