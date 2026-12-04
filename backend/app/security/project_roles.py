from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import ProjectMember, ProjectOwner
from app.security.permissions import require_project_scope


PROJECT_OWNER_ROLES = frozenset({"owner"})
PROJECT_EDITOR_ROLES = frozenset({"owner", "editor"})
PROJECT_VIEWER_ROLES = frozenset({"owner", "editor", "viewer"})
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


def has_project_role(session: Session, project_id: UUID, user_id: UUID, allowed_roles: frozenset[str]) -> bool:
    return bool(project_roles(session, project_id, user_id) & allowed_roles)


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
    if has_project_role(session, project_id, user_id, allowed_roles):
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


def project_operations(session: Session, project_id: UUID, user_id: UUID, *, governance_owner: bool = True) -> frozenset[str]:
    """Operations the user may perform in the project: every operation for an Owner, the member's template
    (or the built-in template of its editor/viewer row, D514-04), nothing for a non-member. With
    governance_owner=False the Owner governance relationship alone grants nothing (CHG-518 D518-10)."""
    from app.db.models import ProjectRoleTemplate

    if governance_owner and session.get(ProjectOwner, (project_id, user_id)) is not None:
        return frozenset(PROJECT_OPERATIONS)
    rows = session.execute(
        select(ProjectMember.project_role, ProjectMember.role_template_id).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user_id
        )
    ).all()
    if not rows:
        return frozenset()
    if any(role == "owner" for role, _ in rows):
        return frozenset(PROJECT_OPERATIONS)
    role, template_id = rows[0]
    template = (
        session.get(ProjectRoleTemplate, template_id)
        if template_id is not None
        else session.scalar(select(ProjectRoleTemplate).where(ProjectRoleTemplate.builtin_key == role))
    )
    if template is None or template.deleted_at is not None:
        return frozenset()
    return frozenset(template.operations) & frozenset(PROJECT_OPERATIONS)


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
