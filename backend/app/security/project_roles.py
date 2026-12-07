from __future__ import annotations

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import ProjectMember, ProjectOwner
from app.security.permissions import require_project_scope


PROJECT_OWNER_ROLES = frozenset({"owner"})
PROJECT_ROLE_PRECEDENCE = ("owner", "editor", "viewer")


def canonical_project_role(roles: set[str]) -> str | None:
    return next((role for role in PROJECT_ROLE_PRECEDENCE if role in roles), None)


def project_roles(session: Session, project_id: UUID, user_id: UUID) -> set[str]:
    roles = set(
        session.scalars(
            select(ProjectMember.project_role).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
    )
    if session.get(ProjectOwner, (project_id, user_id)) is not None:
        roles.add("owner")
    canonical = canonical_project_role(roles)
    return {canonical} if canonical is not None else set()


def require_project_role(
    session: Session,
    project_id: UUID,
    user_id: UUID,
    visible_project_ids: set[UUID],
    allowed_roles: frozenset[str],
    *,
    code: str = "project_role_required",
    message: str = "Project role is required for this operation",
) -> None:
    require_project_scope(project_id, visible_project_ids)
    if project_roles(session, project_id, user_id) & allowed_roles:
        return
    raise AppError(code, message, status_code=403)


# CHG-514 PROLE514-001: project operations a role template switches on or off. Viewing project content is
# always allowed to members and is not part of a template; Owner governance is never part of one (D514-01).
PROJECT_OPERATIONS = (
    "upload",
    "update_source",
    "extract",
    "edit_content",
    "references",
    "submit_review",
    "manage_documents",
    "validation_questions",
    "chat_test",
    "view_graph",
)
# Operations that do not write project content; a template with only these makes a viewer-class member (D514-03).
READ_ONLY_OPERATIONS = frozenset({"chat_test", "view_graph"})


def member_class_for_operations(operations) -> str:
    return "viewer" if set(operations) <= READ_ONLY_OPERATIONS else "editor"


def project_operations(session: Session, project_id: UUID, user_id: UUID) -> frozenset[str]:
    """Operations the user may perform in the project: every operation for an Owner, the member's template
    (or the built-in template of its editor/viewer row, D514-04), nothing for a non-member."""
    return project_operations_map(session, [project_id], user_id)[project_id]


def project_operations_map(session: Session, project_ids, user_id: UUID) -> dict[UUID, frozenset[str]]:
    """`project_operations` for many projects in at most three queries (CHG-535 PERF535-003)."""
    from app.db.models import ProjectRoleTemplate

    ids = list(dict.fromkeys(project_ids))
    result: dict[UUID, frozenset[str]] = {project_id: frozenset() for project_id in ids}
    if not ids:
        return result
    everything = frozenset(PROJECT_OPERATIONS)
    owned = set(session.scalars(select(ProjectOwner.project_id).where(ProjectOwner.project_id.in_(ids), ProjectOwner.user_id == user_id)))
    first_row: dict[UUID, tuple[str, UUID | None]] = {}
    for project_id, role, template_id in session.execute(
        select(ProjectMember.project_id, ProjectMember.project_role, ProjectMember.role_template_id).where(
            ProjectMember.project_id.in_(ids), ProjectMember.user_id == user_id
        )
    ):
        if role == "owner":
            owned.add(project_id)
        first_row.setdefault(project_id, (role, template_id))
    template_ids = {template_id for role, template_id in first_row.values() if template_id is not None}
    builtin_keys = {role for role, template_id in first_row.values() if template_id is None}
    templates = list(session.scalars(select(ProjectRoleTemplate).where(
        or_(ProjectRoleTemplate.id.in_(template_ids), ProjectRoleTemplate.builtin_key.in_(builtin_keys))
    ))) if template_ids or builtin_keys else []
    by_id = {template.id: template for template in templates}
    by_key = {template.builtin_key: template for template in templates if template.builtin_key}
    for project_id in ids:
        if project_id in owned:
            result[project_id] = everything
            continue
        if project_id not in first_row:
            continue
        role, template_id = first_row[project_id]
        template = by_id.get(template_id) if template_id is not None else by_key.get(role)
        if template is not None and template.deleted_at is None:
            result[project_id] = frozenset(template.operations) & everything
    return result


def has_project_operation(session: Session, project_id: UUID, user_id: UUID, operation: str) -> bool:
    if operation not in PROJECT_OPERATIONS:
        raise ValueError(f"unknown project operation: {operation}")
    return operation in project_operations(session, project_id, user_id)


def require_project_operation(
    session: Session,
    project_id: UUID,
    user_id: UUID,
    visible_project_ids: set[UUID],
    operation: str,
    *,
    code: str = "project_editor_required",
    message: str = "Your project role does not allow this operation",
) -> None:
    """CHG-514 D514-05: the single check for project operations; existing endpoints keep their 403 codes."""
    require_project_scope(project_id, visible_project_ids)
    if has_project_operation(session, project_id, user_id, operation):
        return
    raise AppError(code, message, status_code=403)
