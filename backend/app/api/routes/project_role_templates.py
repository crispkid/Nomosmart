"""Project role template management (CHG-514 PROLE514-002/006/007)."""
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.schemas import ProjectRoleTemplateCreate, ProjectRoleTemplateResponse, ProjectRoleTemplateUpdate
from app.core.errors import AppError
from app.db.models import ProjectRoleTemplate
from app.db.session import get_db
from app.domain.project_role_templates import (
    live_template,
    normalized_operations,
    projects_using,
    sync_member_classes,
    template_usage,
)
from app.security.context import IdentityContext, get_identity_context
from app.security.permissions import MENU_KNOWLEDGE_PROJECTS, SYSTEM_PROJECT_ROLES, SYSTEM_PROJECT_SETTINGS, PermissionAction, has_menu_permission, has_system_permission, require_system_permission
from app.services.audit import add_audit

router = APIRouter(prefix="/project-role-templates", tags=["project-role-templates"])


def _response(session: Session, templates: list[ProjectRoleTemplate]) -> list[ProjectRoleTemplateResponse]:
    usage = template_usage(session, [template.id for template in templates])
    return [
        ProjectRoleTemplateResponse(
            id=template.id, name=template.name, description=template.description, operations=list(template.operations),
            builtin_key=template.builtin_key, is_active=template.is_active, lock_version=template.lock_version,
            member_count=usage.get(template.id, (0, 0))[0], project_count=usage.get(template.id, (0, 0))[1],
            created_at=template.created_at, updated_at=template.updated_at,
        )
        for template in templates
    ]


def _name_taken(session: Session, name: str, exclude: UUID | None = None) -> bool:
    statement = select(ProjectRoleTemplate.id).where(ProjectRoleTemplate.name == name, ProjectRoleTemplate.deleted_at.is_(None))
    if exclude is not None:
        statement = statement.where(ProjectRoleTemplate.id != exclude)
    return session.scalar(statement) is not None


@router.get("", response_model=list[ProjectRoleTemplateResponse])
def list_templates(
    response: Response,
    include_inactive: bool = True,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> list[ProjectRoleTemplateResponse]:
    # Template managers see every template; project Owners choosing a member's template see the active ones.
    manager = has_system_permission(context.grants, SYSTEM_PROJECT_ROLES, PermissionAction.VIEW)
    # Project Owners (Knowledge Projects) and project settings administrators choose templates for members.
    chooser = has_menu_permission(list(context.grants), MENU_KNOWLEDGE_PROJECTS, PermissionAction.VIEW) or has_system_permission(
        context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.VIEW)
    if not manager and not chooser:
        require_system_permission(context.grants, SYSTEM_PROJECT_ROLES, PermissionAction.VIEW)
    statement = select(ProjectRoleTemplate).where(ProjectRoleTemplate.deleted_at.is_(None))
    if not (manager and include_inactive):
        statement = statement.where(ProjectRoleTemplate.is_active.is_(True))
    templates = list(session.scalars(statement.order_by(ProjectRoleTemplate.builtin_key.is_(None), ProjectRoleTemplate.name, ProjectRoleTemplate.id)))
    response.headers["X-Total-Count"] = str(len(templates))
    return _response(session, templates)


@router.post("", response_model=ProjectRoleTemplateResponse, status_code=201)
def create_template(
    payload: ProjectRoleTemplateCreate,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectRoleTemplateResponse:
    require_system_permission(context.grants, SYSTEM_PROJECT_ROLES, PermissionAction.CREATE)
    name = payload.name.strip()
    if not name:
        raise AppError("project_role_template_name_required", "Template name is required", status_code=422)
    operations = normalized_operations(payload.operations)
    if _name_taken(session, name):
        raise AppError("project_role_template_name_conflict", "Template name already exists", status_code=409)
    template = ProjectRoleTemplate(name=name, description=payload.description, operations=operations, is_active=True, lock_version=1, created_by=context.user_id)
    session.add(template)
    try:
        session.flush()
        add_audit(session, actor_user_id=context.user_id, action="project_role_template.create", resource_type="project_role_template", resource_id=template.id, result="success", request_id=request.state.request_id, summary={"name": name, "operations": operations})
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError("project_role_template_name_conflict", "Template name already exists", status_code=409) from exc
    session.refresh(template)
    return _response(session, [template])[0]


@router.put("/{template_id}", response_model=ProjectRoleTemplateResponse)
def update_template(
    template_id: UUID,
    payload: ProjectRoleTemplateUpdate,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectRoleTemplateResponse:
    require_system_permission(context.grants, SYSTEM_PROJECT_ROLES, PermissionAction.EDIT)
    template = live_template(session, template_id, for_update=True)
    if template.builtin_key is not None:
        raise AppError("project_role_template_builtin", "Built-in templates cannot be changed; copy one instead", status_code=409)
    if template.lock_version != payload.lock_version:
        raise AppError("stale_project_role_template", "Template was changed by another request", status_code=409)
    changes = payload.model_dump(exclude_unset=True, exclude={"lock_version"})
    if not changes:
        raise AppError("project_role_template_update_empty", "Template update must include a change", status_code=422)
    summary: dict[str, object] = {}
    if "name" in changes:
        name = (changes["name"] or "").strip()
        if not name:
            raise AppError("project_role_template_name_required", "Template name is required", status_code=422)
        if _name_taken(session, name, exclude=template.id):
            raise AppError("project_role_template_name_conflict", "Template name already exists", status_code=409)
        summary["name"] = {"before": template.name, "after": name}
        template.name = name
    if "description" in changes:
        template.description = changes["description"]
    if "operations" in changes:
        if changes["operations"] is None:
            raise AppError("project_role_template_operations_required", "Choose at least one project operation", status_code=422)
        operations = normalized_operations(changes["operations"])
        summary["operations"] = {"before": list(template.operations), "after": operations}
        template.operations = operations
    if "is_active" in changes:
        if changes["is_active"] is None:
            raise AppError("invalid_project_role_template_state", "Active state cannot be null", status_code=422)
        summary["is_active"] = {"before": template.is_active, "after": changes["is_active"]}
        template.is_active = bool(changes["is_active"])
    template.lock_version += 1
    template.updated_at = datetime.now(UTC)
    session.flush()
    # Members follow the new operations from the next request; their editor/viewer class is kept in step.
    summary["members_updated"] = sync_member_classes(session, template)
    add_audit(session, actor_user_id=context.user_id, action="project_role_template.update", resource_type="project_role_template", resource_id=template.id, result="success", request_id=request.state.request_id, summary=summary)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AppError("project_role_template_name_conflict", "Template name already exists", status_code=409) from exc
    session.refresh(template)
    return _response(session, [template])[0]


@router.delete("/{template_id}", response_model=ProjectRoleTemplateResponse)
def delete_template(
    template_id: UUID,
    request: Request,
    lock_version: int = Query(ge=1),
    confirmation_name: str = Query(min_length=1, max_length=100),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectRoleTemplateResponse:
    require_system_permission(context.grants, SYSTEM_PROJECT_ROLES, PermissionAction.DELETE)
    template = live_template(session, template_id, for_update=True)
    if template.builtin_key is not None:
        raise AppError("project_role_template_builtin", "Built-in templates cannot be deleted", status_code=409)
    if confirmation_name != template.name:
        raise AppError("project_role_template_confirmation_mismatch", "Confirmation name does not match the template", status_code=422)
    if template.lock_version != lock_version:
        raise AppError("stale_project_role_template", "Template was changed by another request", status_code=409)
    members, projects = template_usage(session, [template.id]).get(template.id, (0, 0))
    if members:
        raise AppError("project_role_template_in_use", "Reassign the members using this template first", status_code=409,
                       details={"member_count": members, "project_count": projects, "projects": projects_using(session, template.id)})
    template.deleted_at = datetime.now(UTC)
    template.deleted_by = context.user_id
    template.is_active = False
    template.lock_version += 1
    add_audit(session, actor_user_id=context.user_id, action="project_role_template.delete", resource_type="project_role_template", resource_id=template.id, result="success", request_id=request.state.request_id, summary={"name": template.name})
    session.commit()
    session.refresh(template)
    return _response(session, [template])[0]

