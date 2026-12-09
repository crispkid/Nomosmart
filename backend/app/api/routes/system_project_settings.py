"""System management: project settings managed by administrators (CHG-486 PSET486-001..007).

Administrators with the System Management permission see every project's models, members and rerank switch here
and change them for one or many projects at once. Each project is processed in its own transaction; one project's
failure never undoes another (D486-10). The project settings page keeps its own Owner-only APIs (PSET486-007).
"""
from __future__ import annotations

from datetime import UTC, datetime
import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.sql_like import contains_pattern
from app.db.models import AIModel, Project, ProjectMember, ProjectOwner, User, ProjectRoleTemplate
from app.db.session import get_db
from app.domain.embedding_rebuild import require_project_not_rebuilding
from app.domain.project_access import resolve_project_models
from app.domain.project_members import validate_project_member_candidates
from app.domain.project_model_changes import MODEL_FIELDS, model_change_audit
from app.domain.retrieval_tuning import system_rerank_available
from app.security.context import IdentityContext, get_identity_context
from app.security.permissions import SYSTEM_PROJECT_SETTINGS, PermissionAction, require_system_permission
from app.security.project_roles import canonical_project_role
from app.services.audit import add_audit
from app.domain.project_role_templates import member_assignment, template_labels

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/system/project-settings", tags=["system"])
AUDIT_SOURCE = "system_project_settings"
MAX_BATCH_PROJECTS = 200
PROJECT_ROLES = frozenset({"owner", "editor", "viewer"})  # same set as the project settings page


class ProjectSettingsMember(BaseModel):
    user_id: UUID
    display_name: str
    email: str | None = None
    role: str
    # CHG-514: the member's role template (Owners have none).
    role_template_id: UUID | None = None
    role_template_name: str | None = None
    role_template_builtin_key: str | None = None


class ProjectSettingsModel(BaseModel):
    id: UUID
    name: str


class ProjectSettingsItem(BaseModel):
    id: UUID
    name: str
    status: str
    llm_model: ProjectSettingsModel | None = None
    embedding_model: ProjectSettingsModel | None = None
    ocr_model: ProjectSettingsModel | None = None
    tagging_model: ProjectSettingsModel | None = None  # CHG-510 TAGM510-002; None = system default
    owners: list[ProjectSettingsMember] = Field(default_factory=list)
    member_count: int = 0
    rerank_enabled: bool = False
    members: list[ProjectSettingsMember] | None = None


class ProjectSettingsPage(BaseModel):
    items: list[ProjectSettingsItem]
    total: int
    offset: int
    limit: int
    rerank_available: bool
    rerank_enabled_count: int = 0  # active projects whose switch is on (RERANK486-003 confirmation)


class ProjectSettingsBatch(BaseModel):
    action: Literal["set_models", "put_member", "remove_member", "set_rerank"]
    project_ids: list[UUID] = Field(min_length=1, max_length=MAX_BATCH_PROJECTS)
    llm_model_id: UUID | None = None
    embedding_model_id: UUID | None = None
    ocr_model_id: UUID | None = None
    # The Tagging model, set together with the other models.
    tagging_model_id: UUID | None = None  # CHG-510 TAGM510-002
    # CHG-510 PMOD510-005 (D510-16): optional record that the administrator confirmed the listed impacts.
    impact_acknowledged: bool | None = None
    acknowledged_impacts: list[Annotated[str, StringConstraints(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=20)
    user_id: UUID | None = None
    role: str | None = None
    # The member's role template; a role alone maps to its built-in template.
    role_template_id: UUID | None = None  # CHG-514 D514-08
    rerank_enabled: bool | None = None


class ProjectSettingsResult(BaseModel):
    project_id: UUID
    status: Literal["updated", "unchanged", "failed"]
    error_code: str | None = None


class ProjectSettingsBatchResponse(BaseModel):
    results: list[ProjectSettingsResult]


@router.get("", response_model=ProjectSettingsPage)
def list_project_settings(
    q: str | None = Query(default=None, max_length=100),
    status: Literal["active", "archived"] = Query(default="active"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectSettingsPage:
    """PSET486-001: every project (no membership needed), names and settings only, never document content."""
    require_system_permission(context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.VIEW)
    query = select(Project).where(Project.status == status)
    if q and q.strip():
        pattern = contains_pattern(q.strip())
        query = query.where(Project.name.ilike(pattern, escape="\\"))
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    projects = list(session.scalars(query.order_by(Project.name, Project.id).offset(offset).limit(limit)))
    enabled = session.scalar(select(func.count()).select_from(Project).where(Project.status == "active", Project.rerank_enabled.is_(True))) or 0
    return ProjectSettingsPage(items=_items(session, projects, with_members=False), total=total, offset=offset, limit=limit,
                               rerank_available=system_rerank_available(session), rerank_enabled_count=enabled)


@router.get("/{project_id}", response_model=ProjectSettingsItem)
def get_project_settings(project_id: UUID, context: IdentityContext = Depends(get_identity_context),
                         session: Session = Depends(get_db)) -> ProjectSettingsItem:
    require_system_permission(context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.VIEW)
    project = session.get(Project, project_id)
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    return _items(session, [project], with_members=True)[0]


@router.post("/batch", response_model=ProjectSettingsBatchResponse)
def batch_project_settings(payload: ProjectSettingsBatch, request: Request, context: IdentityContext = Depends(get_identity_context),
                           session: Session = Depends(get_db)) -> ProjectSettingsBatchResponse:
    """PSET486-002..006: apply one change to each listed project; every project succeeds or fails on its own."""
    require_system_permission(context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.EDIT)
    _validate_batch(session, payload)
    results: list[ProjectSettingsResult] = []
    for project_id in dict.fromkeys(payload.project_ids):
        try:
            changed = _apply(session, payload, project_id, actor=context.user_id, request_id=request.state.request_id)
            session.commit()
            results.append(ProjectSettingsResult(project_id=project_id, status="updated" if changed else "unchanged"))
        except AppError as exc:
            session.rollback()
            results.append(ProjectSettingsResult(project_id=project_id, status="failed", error_code=exc.code))
        except SQLAlchemyError as exc:
            # CHG-535 PERMAPI535-001: a database conflict fails only this project; earlier projects stay committed.
            session.rollback()
            logger.warning("project settings batch item failed", extra={"project_id": str(project_id), "error_type": type(exc).__name__})
            results.append(ProjectSettingsResult(project_id=project_id, status="failed", error_code="project_settings_write_failed"))
    return ProjectSettingsBatchResponse(results=results)


def _validate_batch(session: Session, payload: ProjectSettingsBatch) -> None:
    if payload.action == "set_models":
        if payload.embedding_model_id is not None:
            # CHG-511 REEMB511-010 (Q511-6 B): the Embedding model is changed one project at a time on its own page.
            raise AppError("embedding_change_single_project_only", "Change the Embedding model on the Embedding change page", status_code=422)
        if all(getattr(payload, field) is None for field in MODEL_FIELDS):
            raise AppError("project_model_required", "Choose at least one model to set", status_code=422)
    elif payload.action in ("put_member", "remove_member"):
        if payload.user_id is None:
            raise AppError("project_member_required", "Choose the user to add or remove", status_code=422)
        if payload.action == "put_member":
            if payload.role not in PROJECT_ROLES:
                raise AppError("invalid_project_role", "Project roles must be owner, editor, or viewer", status_code=422)
            validate_project_member_candidates(session, {payload.user_id})
    elif payload.action == "set_rerank":
        if payload.rerank_enabled is None:
            raise AppError("rerank_enabled_required", "rerank_enabled is required", status_code=422)
        if payload.rerank_enabled and not system_rerank_available(session):
            raise AppError("rerank_disabled_by_system", "Reranking is not enabled in the system settings", status_code=409)


def _apply(session: Session, payload: ProjectSettingsBatch, project_id: UUID, *, actor: UUID, request_id: str | None) -> bool:
    project = session.scalar(select(Project).where(Project.id == project_id).with_for_update())
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    if project.status != "active":
        raise AppError("project_archived", "Archived projects cannot be changed", status_code=409)
    # No change while the project's vectors are rebuilt.
    require_project_not_rebuilding(session, project.id)  # CHG-511 REEMB511-004
    if payload.action == "set_models":
        return _set_models(session, project, payload, actor=actor, request_id=request_id)
    if payload.action == "set_rerank":
        if project.rerank_enabled == payload.rerank_enabled:
            return False
        project.rerank_enabled = bool(payload.rerank_enabled)
        _audit(session, project.id, "project.rerank.update", {"rerank_enabled": project.rerank_enabled}, actor, request_id)
        return True
    if payload.action == "put_member":
        return _put_member(session, project, payload.user_id, payload.role, payload.role_template_id, actor=actor, request_id=request_id)
    return _remove_member(session, project, payload.user_id, actor=actor, request_id=request_id)


def _set_models(session: Session, project: Project, payload: ProjectSettingsBatch, *, actor: UUID, request_id: str | None) -> bool:
    requested = {field: getattr(payload, field) for field in MODEL_FIELDS}
    changes = {field: value for field, value in requested.items() if value is not None and getattr(project, field) != value}
    if not changes:
        return False
    # Same rules as the project settings page: the resulting set of four models must be active and valid.
    llm, embedding, ocr, tagging = resolve_project_models(
        session,
        llm_model_id=changes.get("llm_model_id", project.llm_model_id),
        embedding_model_id=changes.get("embedding_model_id", project.embedding_model_id),
        ocr_model_id=changes.get("ocr_model_id", project.ocr_model_id),
        tagging_model_id=changes.get("tagging_model_id", project.tagging_model_id),
    )
    resolved = {"llm_model_id": llm, "embedding_model_id": embedding, "ocr_model_id": ocr, "tagging_model_id": tagging}
    old_models = {field: getattr(project, field) for field in MODEL_FIELDS}
    old = {field: str(getattr(project, field)) if getattr(project, field) else None for field in changes}
    for field in changes:
        setattr(project, field, resolved[field])
    project.lock_version += 1
    summary = {"fields": sorted(changes), "old": old, "new": {field: str(resolved[field]) for field in changes}}
    summary.update(model_change_audit(old_models, {field: resolved[field] for field in changes},
                                      acknowledged=payload.impact_acknowledged, impacts=payload.acknowledged_impacts))
    _audit(session, project.id, "project.update", summary, actor, request_id)
    return True


def _put_member(session: Session, project: Project, user_id: UUID, role: str, template_id: UUID | None, *, actor: UUID, request_id: str | None) -> bool:
    current = session.execute(select(ProjectMember.project_role, ProjectMember.role_template_id).where(
        ProjectMember.project_id == project.id, ProjectMember.user_id == user_id)).all()
    previous = canonical_project_role({row[0] for row in current})
    if session.get(ProjectOwner, (project.id, user_id)) is not None:
        previous = "owner"
    # CHG-514 PROLE514-003: non-Owner members get a role template (the built-in one of the role by default).
    stored_role, stored_template = member_assignment(session, role, template_id)
    previous_template = current[0][1] if len(current) == 1 and previous != "owner" else None
    if previous == stored_role and (previous == "owner" or previous_template == stored_template):
        return False
    if previous == "owner":
        _require_other_owner(session, project.id, user_id)
    session.execute(delete(ProjectMember).where(ProjectMember.project_id == project.id, ProjectMember.user_id == user_id))
    session.execute(delete(ProjectOwner).where(ProjectOwner.project_id == project.id, ProjectOwner.user_id == user_id))
    now = datetime.now(UTC)
    session.add(ProjectMember(project_id=project.id, user_id=user_id, project_role=stored_role, role_template_id=stored_template, created_at=now))
    if stored_role == "owner":
        session.add(ProjectOwner(project_id=project.id, user_id=user_id, created_at=now))
    project.lock_version += 1
    _audit(session, project.id, "project.member.replace", {"user_id": str(user_id), "before_role": previous, "after_role": stored_role,
                                                           "roles": [stored_role], "role_template_id": str(stored_template) if stored_template else None},
           actor, request_id)
    return True


def _remove_member(session: Session, project: Project, user_id: UUID, *, actor: UUID, request_id: str | None) -> bool:
    is_member = session.scalar(select(func.count()).select_from(ProjectMember).where(
        ProjectMember.project_id == project.id, ProjectMember.user_id == user_id)) or 0
    is_owner = session.get(ProjectOwner, (project.id, user_id)) is not None
    if not is_member and not is_owner:
        return False
    if is_owner:
        _require_other_owner(session, project.id, user_id)
    session.execute(delete(ProjectMember).where(ProjectMember.project_id == project.id, ProjectMember.user_id == user_id))
    session.execute(delete(ProjectOwner).where(ProjectOwner.project_id == project.id, ProjectOwner.user_id == user_id))
    project.lock_version += 1
    _audit(session, project.id, "project.member.remove", {"user_id": str(user_id)}, actor, request_id)
    return True


def _require_other_owner(session: Session, project_id: UUID, user_id: UUID) -> None:
    """PSET486-004: a project keeps at least one Owner."""
    others = session.scalar(select(func.count()).select_from(ProjectOwner).where(
        ProjectOwner.project_id == project_id, ProjectOwner.user_id != user_id)) or 0
    if others < 1:
        raise AppError("last_project_owner", "A project must retain at least one Owner", status_code=409)


def _audit(session: Session, project_id: UUID, action: str, summary: dict, actor: UUID, request_id: str | None) -> None:
    add_audit(session, actor_user_id=actor, action=action, resource_type="project", resource_id=project_id, result="success",
              request_id=request_id, summary={**summary, "source": AUDIT_SOURCE})


def _items(session: Session, projects: list[Project], *, with_members: bool) -> list[ProjectSettingsItem]:
    if not projects:
        return []
    ids = [project.id for project in projects]
    model_ids = {value for project in projects for value in (project.llm_model_id, project.embedding_model_id, project.ocr_model_id, project.tagging_model_id) if value}
    models = {model.id: model for model in session.scalars(select(AIModel).where(AIModel.id.in_(model_ids)))} if model_ids else {}
    member_rows = session.execute(
        select(ProjectMember.project_id, ProjectMember.project_role, User.id, User.display_name, User.email, ProjectMember.role_template_id)
        .join(User, User.id == ProjectMember.user_id).where(ProjectMember.project_id.in_(ids))
        .order_by(User.display_name, User.id)).all()
    owner_rows = session.execute(select(ProjectOwner.project_id, User.id, User.display_name, User.email)
                                 .join(User, User.id == ProjectOwner.user_id).where(ProjectOwner.project_id.in_(ids))
                                 .order_by(User.display_name, User.id)).all()
    roles: dict[UUID, dict[UUID, set[str]]] = {}
    people: dict[UUID, tuple[str, str | None]] = {}
    member_templates: dict[tuple[UUID, UUID], UUID | None] = {}
    for project_id, role, user_id, name, email, template_id in member_rows:
        roles.setdefault(project_id, {}).setdefault(user_id, set()).add(role)
        people[user_id] = (name, email)
        member_templates[(project_id, user_id)] = template_id
    builtins = {template.builtin_key: template for template in session.scalars(select(ProjectRoleTemplate).where(ProjectRoleTemplate.builtin_key.is_not(None)))}
    labels = template_labels(session, {value for value in member_templates.values() if value})

    def template_of(project_id: UUID, user_id: UUID, role: str):
        if role == "owner":
            return None
        template_id = member_templates.get((project_id, user_id))
        return labels.get(template_id) if template_id else builtins.get(role)
    for project_id, user_id, name, email in owner_rows:
        roles.setdefault(project_id, {}).setdefault(user_id, set()).add("owner")
        people[user_id] = (name, email)

    def model_ref(model_id: UUID | None) -> ProjectSettingsModel | None:
        model = models.get(model_id) if model_id else None
        return ProjectSettingsModel(id=model.id, name=model.name) if model is not None else None

    items: list[ProjectSettingsItem] = []
    for project in projects:
        members = []
        for user_id, user_roles in roles.get(project.id, {}).items():
            role = canonical_project_role(user_roles) or "viewer"
            template = template_of(project.id, user_id, role)
            members.append(ProjectSettingsMember(user_id=user_id, display_name=people[user_id][0], email=people[user_id][1], role=role,
                                                 role_template_id=template.id if template else None,
                                                 role_template_name=template.name if template else None,
                                                 role_template_builtin_key=template.builtin_key if template else None))
        members.sort(key=lambda member: (member.display_name.lower(), str(member.user_id)))
        items.append(ProjectSettingsItem(
            id=project.id, name=project.name, status=project.status,
            llm_model=model_ref(project.llm_model_id), embedding_model=model_ref(project.embedding_model_id),
            ocr_model=model_ref(project.ocr_model_id), tagging_model=model_ref(project.tagging_model_id),
            owners=[member for member in members if member.role == "owner"], member_count=len(members),
            rerank_enabled=project.rerank_enabled, members=members if with_members else None,
        ))
    return items
