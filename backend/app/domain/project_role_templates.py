"""Project role templates (CHG-514 PROLE514-001..007, D514-03/04/08)."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import Project, ProjectMember, ProjectRoleTemplate
from app.security.project_roles import PROJECT_OPERATIONS, member_class_for_operations


def normalized_operations(operations: list[str]) -> list[str]:
    """Known operations in the canonical order; at least one is required."""
    unknown = sorted(set(operations) - set(PROJECT_OPERATIONS))
    if unknown:
        raise AppError("invalid_project_operation", "Unknown project operation", status_code=422, details={"operations": unknown})
    chosen = [operation for operation in PROJECT_OPERATIONS if operation in set(operations)]
    if not chosen:
        raise AppError("project_role_template_operations_required", "Choose at least one project operation", status_code=422)
    return chosen


def builtin_template(session: Session, key: str) -> ProjectRoleTemplate:
    template = session.scalar(select(ProjectRoleTemplate).where(ProjectRoleTemplate.builtin_key == key))
    if template is None:  # pragma: no cover - created by migration V074
        raise AppError("project_role_template_not_found", "Built-in project role template is missing", status_code=500)
    return template


def live_template(session: Session, template_id: UUID, *, for_update: bool = False, for_share: bool = False) -> ProjectRoleTemplate:
    statement = select(ProjectRoleTemplate).where(ProjectRoleTemplate.id == template_id, ProjectRoleTemplate.deleted_at.is_(None))
    if for_update:
        statement = statement.with_for_update()
    elif for_share:
        statement = statement.with_for_update(read=True)
    template = session.scalar(statement)
    if template is None:
        raise AppError("project_role_template_not_found", "Project role template was not found", status_code=404)
    return template


def member_assignment(session: Session, role: str, template_id: UUID | None) -> tuple[str, UUID | None]:
    """(stored project_role, role_template_id) for a member: Owners never use a template; editor/viewer without a
    template use the matching built-in one; a chosen template must be active and decides the member class."""
    if role == "owner":
        if template_id is not None:
            raise AppError("project_role_template_owner", "Project Owners do not use a role template", status_code=422)
        return "owner", None
    if template_id is None:
        return role, builtin_template(session, role).id
    # CHG-535 PERMAPI535-002: hold the template until the assignment commits, so a concurrent delete
    # (which locks it for update) waits and then sees the new member instead of leaving it on a deleted template.
    template = live_template(session, template_id, for_share=True)
    if not template.is_active:
        raise AppError("project_role_template_inactive", "Disabled role templates cannot be assigned", status_code=422)
    return member_class_for_operations(template.operations), template.id


def sync_member_classes(session: Session, template: ProjectRoleTemplate) -> int:
    """Keep each member's editor/viewer class in line with its template (D514-03)."""
    result = session.execute(
        update(ProjectMember)
        .where(ProjectMember.role_template_id == template.id, ProjectMember.project_role != "owner")
        .values(project_role=member_class_for_operations(template.operations))
    )
    return int(result.rowcount or 0)


def template_usage(session: Session, template_ids: list[UUID]) -> dict[UUID, tuple[int, int]]:
    """template id -> (members, projects); built-in templates also count their editor/viewer rows without a template."""
    if not template_ids:
        return {}
    templates = {row.id: row for row in session.scalars(select(ProjectRoleTemplate).where(ProjectRoleTemplate.id.in_(template_ids)))}
    usage: dict[UUID, tuple[int, int]] = {}
    for template_id, template in templates.items():
        condition = ProjectMember.role_template_id == template_id
        if template.builtin_key:
            condition = condition | ((ProjectMember.role_template_id.is_(None)) & (ProjectMember.project_role == template.builtin_key))
        members, projects = session.execute(
            select(func.count(), func.count(func.distinct(ProjectMember.project_id))).select_from(ProjectMember).where(condition)
        ).one()
        usage[template_id] = (int(members), int(projects))
    return usage


def projects_using(session: Session, template_id: UUID, limit: int = 50) -> list[str]:
    return list(
        session.scalars(
            select(Project.name)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.role_template_id == template_id)
            .group_by(Project.id, Project.name)
            .order_by(Project.name)
            .limit(limit)
        )
    )


def template_labels(session: Session, template_ids: set[UUID]) -> dict[UUID, ProjectRoleTemplate]:
    if not template_ids:
        return {}
    return {row.id: row for row in session.scalars(select(ProjectRoleTemplate).where(ProjectRoleTemplate.id.in_(template_ids)))}
