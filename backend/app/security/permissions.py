from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.core.errors import AppError


class PermissionAction(StrEnum):
    VIEW = "view"
    CREATE = "create"
    EDIT = "edit"
    DELETE = "delete"
    EXECUTE = "execute"


MENU_MODULE = "Menu"
MENU_KNOWLEDGE_PROJECTS = "KnowledgeProjects"
MENU_REPORTS = "Reports"
MENU_SYSTEM_MANAGEMENT = "SystemManagement"
PROJECT_MODULE = "Project"
PROJECT_ARCHIVE = "ProjectArchive"
REPORT_MODULE = "Report"
REPORT_MODEL_REPORT = "ModelReport"
# CHG-467 REVROUTE467-008: independent permission to reassign or force-return review tasks.
APPROVAL_MODULE = "Approval"
APPROVAL_ADMINISTRATION = "ApprovalAdministration"

# CHG-513 SYSPERM513-007: all-project report scope (formerly implied by SystemManagement.view).
REPORT_ALL_PROJECTS = "AllProjects"

# CHG-513 SYSPERM513-001: system management is split into one permission row per settings area.
SYSTEM_MODULE = "System"
SYSTEM_PEOPLE = "People"
SYSTEM_IDENTITY = "Identity"
SYSTEM_AI = "AI"
SYSTEM_DOCUMENTS = "Documents"
SYSTEM_QUESTION_ANSWERING = "QuestionAnswering"
SYSTEM_PROJECT_SETTINGS = "ProjectSettings"
SYSTEM_APPROVALS = "Approvals"
SYSTEM_API_KEYS = "ApiKeys"
SYSTEM_GENERAL = "General"
SYSTEM_STATUS = "Status"
# CHG-514 D514-07: project role templates.
SYSTEM_PROJECT_ROLES = "ProjectRoles"

_VIEW_EDIT = frozenset({PermissionAction.VIEW, PermissionAction.EDIT})
_CRUD = frozenset({PermissionAction.VIEW, PermissionAction.CREATE, PermissionAction.EDIT, PermissionAction.DELETE})

SYSTEM_AREA_ACTIONS: dict[str, frozenset[PermissionAction]] = {
    SYSTEM_PEOPLE: _CRUD,
    SYSTEM_IDENTITY: _VIEW_EDIT,
    SYSTEM_AI: _CRUD,
    SYSTEM_DOCUMENTS: _VIEW_EDIT,
    SYSTEM_QUESTION_ANSWERING: _VIEW_EDIT,
    SYSTEM_PROJECT_SETTINGS: _VIEW_EDIT,
    SYSTEM_APPROVALS: _VIEW_EDIT,
    SYSTEM_API_KEYS: _CRUD,
    SYSTEM_GENERAL: _VIEW_EDIT,
    SYSTEM_STATUS: frozenset({PermissionAction.VIEW}),
    SYSTEM_PROJECT_ROLES: _CRUD,
}

MENU_PERMISSION_ACTIONS: dict[str, frozenset[PermissionAction]] = {
    MENU_KNOWLEDGE_PROJECTS: frozenset({PermissionAction.VIEW, PermissionAction.CREATE}),
    MENU_REPORTS: frozenset({PermissionAction.VIEW}),
}

MANAGED_PERMISSION_ACTIONS: dict[tuple[str, str], frozenset[PermissionAction]] = {
    **{(MENU_MODULE, function_name): actions for function_name, actions in MENU_PERMISSION_ACTIONS.items()},
    (PROJECT_MODULE, PROJECT_ARCHIVE): frozenset({PermissionAction.EXECUTE}),
    (REPORT_MODULE, REPORT_MODEL_REPORT): frozenset({PermissionAction.VIEW}),
    (REPORT_MODULE, REPORT_ALL_PROJECTS): frozenset({PermissionAction.VIEW}),
    (APPROVAL_MODULE, APPROVAL_ADMINISTRATION): frozenset({PermissionAction.EXECUTE}),
    **{(SYSTEM_MODULE, area): actions for area, actions in SYSTEM_AREA_ACTIONS.items()},
}

# CHG-513 D513-02: the former single SystemManagement row is retired; stored rows are kept but never read.
RETIRED_PERMISSIONS: frozenset[tuple[str, str]] = frozenset({(MENU_MODULE, MENU_SYSTEM_MANAGEMENT)})


@dataclass(frozen=True)
class PermissionGrant:
    module_name: str
    function_name: str
    can_view: bool = False
    can_create: bool = False
    can_edit: bool = False
    can_delete: bool = False
    can_execute: bool = False

    def allows(self, action: PermissionAction) -> bool:
        return {
            PermissionAction.VIEW: self.can_view,
            PermissionAction.CREATE: self.can_create,
            PermissionAction.EDIT: self.can_edit,
            PermissionAction.DELETE: self.can_delete,
            PermissionAction.EXECUTE: self.can_execute,
        }[action]


def has_permission(
    grants: list[PermissionGrant],
    module_name: str,
    function_name: str,
    action: PermissionAction,
) -> bool:
    return any(
        grant.module_name == module_name
        and grant.function_name == function_name
        and grant.allows(action)
        for grant in grants
    )


def has_application_access(grants: list[PermissionGrant] | tuple[PermissionGrant, ...]) -> bool:
    return any(
        grant.can_view
        or grant.can_create
        or grant.can_edit
        or grant.can_delete
        or grant.can_execute
        for grant in grants
    )


def require_application_access(grants: list[PermissionGrant] | tuple[PermissionGrant, ...]) -> None:
    if not has_application_access(grants):
        raise AppError(
            "application_access_denied",
            "Application access has not been granted",
            status_code=403,
        )


def require_permission(
    grants: list[PermissionGrant],
    module_name: str,
    function_name: str,
    action: PermissionAction,
) -> None:
    if not has_permission(grants, module_name, function_name, action):
        raise AppError("permission_denied", "Permission is required for this operation", status_code=403)


def has_menu_permission(grants: list[PermissionGrant], menu_name: str, action: PermissionAction) -> bool:
    return has_permission(grants, MENU_MODULE, menu_name, action)


def require_menu_permission(grants: list[PermissionGrant], menu_name: str, action: PermissionAction) -> None:
    require_permission(grants, MENU_MODULE, menu_name, action)




def has_system_permission(grants: list[PermissionGrant] | tuple[PermissionGrant, ...], area: str, action: PermissionAction) -> bool:
    return has_permission(list(grants), SYSTEM_MODULE, area, action)


def require_system_permission(grants: list[PermissionGrant] | tuple[PermissionGrant, ...], area: str, action: PermissionAction) -> None:
    require_permission(list(grants), SYSTEM_MODULE, area, action)


def has_any_system_view(grants: list[PermissionGrant] | tuple[PermissionGrant, ...]) -> bool:
    return any(has_system_permission(grants, area, PermissionAction.VIEW) for area in SYSTEM_AREA_ACTIONS)


def full_managed_grants() -> tuple[PermissionGrant, ...]:
    """Every managed row with every allowed action (the fixed system-admin matrix, CHG-513 D513-05)."""
    return tuple(
        PermissionGrant(
            module_name,
            function_name,
            can_view=PermissionAction.VIEW in actions,
            can_create=PermissionAction.CREATE in actions,
            can_edit=PermissionAction.EDIT in actions,
            can_delete=PermissionAction.DELETE in actions,
            can_execute=PermissionAction.EXECUTE in actions,
        )
        for (module_name, function_name), actions in MANAGED_PERMISSION_ACTIONS.items()
    )


def grants_within(candidate: list[PermissionGrant] | tuple[PermissionGrant, ...], actor: list[PermissionGrant] | tuple[PermissionGrant, ...]) -> bool:
    """True when every managed action the candidate allows is also allowed to the actor (CHG-513 D513-06)."""
    for (module_name, function_name), actions in MANAGED_PERMISSION_ACTIONS.items():
        for action in actions:
            if has_permission(list(candidate), module_name, function_name, action) and not has_permission(list(actor), module_name, function_name, action):
                return False
    return True


def require_project_scope(project_id: UUID, visible_project_ids: set[UUID]) -> None:
    if project_id not in visible_project_ids:
        raise AppError("project_scope_denied", "Project is outside the current user's scope", status_code=403)
