from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.api.schemas import ProjectEmbeddingRebuildStatus, ProjectModelChangeImpactRequest, ProjectModelChangeImpactResponse, ProjectStatusCounts, ProjectArchiveImpactResponse, ProjectArchiveRequest, ProjectCreate, ProjectMemberCandidate, ProjectMemberCandidatePage, ProjectMemberResponse, ProjectMemberUpdate, ProjectResponse, ProjectRetrievalSettingsResponse, ProjectRetrievalSettingsUpdate, ProjectUpdate
from app.domain.retrieval_tuning import system_rerank_available
from app.core.errors import AppError
from app.core.sql_like import contains_pattern
from app.db.models import AIModel, Document, DocumentVersion, Project, ProjectArchiveRun, ProjectMember, ProjectOwner, User, ProjectRoleTemplate
from app.db.session import get_db
from app.security.context import IdentityContext, get_identity_context
from app.domain.project_access import get_scoped_project as _get_scoped_project, project_response_projection as _project_response_projection, require_project_owner as _require_project_owner, resolve_project_models as _resolve_models
from app.domain.project_archival import archive_impact, begin_project_archive, retry_project_archive_cleanup
from app.domain.project_members import lock_project_for_member_mutation as _lock_project_for_member_mutation, reject_protected_owner_mutation as _reject_protected_owner_mutation, search_project_member_candidates as _search_project_member_candidates, validate_project_member_candidates as _validate_project_member_candidates
from app.security.permissions import (
    MENU_KNOWLEDGE_PROJECTS,
    PROJECT_ARCHIVE,
    PROJECT_MODULE,
    SYSTEM_PROJECT_SETTINGS,
    PermissionAction,
    has_permission,
    has_system_permission,
    require_menu_permission,
)
from app.security.project_roles import canonical_project_role, project_operations_map, project_roles
from app.domain.project_access import archive_authority, project_model_state_expressions
from app.domain import project_overview as _overview
from app.domain.project_model_changes import MODEL_FIELDS, model_change_audit, model_change_impact
from app.domain.embedding_rebuild import latest_run, run_view, start_embedding_change
from app.services.audit import add_audit
from app.domain.project_role_templates import member_assignment, template_labels


router = APIRouter(prefix="/projects", tags=["projects"])
PROJECT_ROLES = frozenset({"owner", "editor", "viewer"})


def _validate_roles(roles: list[str]) -> str:
    if len(roles) != 1:
        raise AppError(
            "invalid_project_role_cardinality",
            "Exactly one Project role is required",
            status_code=422,
        )
    role = roles[0]
    if role not in PROJECT_ROLES:
        raise AppError("invalid_project_role", "Project roles must be owner, editor, or viewer", status_code=422)
    return role


def _reject_repeated_singletons(request: Request, names: tuple[str, ...]) -> None:
    repeated = [name for name in names if len(request.query_params.getlist(name)) > 1]
    if repeated:
        raise AppError(
            "repeated_project_query_parameter",
            "Project list singleton query parameters cannot be repeated",
            status_code=422,
            details={"parameters": repeated},
        )


def _require_project_archive_authority(session: Session, project_id: UUID, context: IdentityContext) -> tuple[Project, bool]:
    require_menu_permission(list(context.grants), MENU_KNOWLEDGE_PROJECTS, PermissionAction.VIEW)
    if project_id not in context.visible_project_ids:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    project = session.get(Project, project_id)
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    is_owner = session.get(ProjectOwner, (project_id, context.user_id)) is not None
    can_execute = has_permission(
        list(context.grants),
        PROJECT_MODULE,
        PROJECT_ARCHIVE,
        PermissionAction.EXECUTE,
    )
    roles = project_roles(session, project_id, context.user_id)
    if not is_owner and canonical_project_role(roles) == "editor":
        raise AppError("project_editor_archive_forbidden", "Project Editors cannot archive or retry archive cleanup", status_code=403)
    if not archive_authority(roles, is_owner=is_owner, can_execute=can_execute):
        raise AppError("project_archive_permission_required", "Project archive execute permission is required", status_code=403)
    return project, is_owner


@router.get("", response_model=list[ProjectResponse])
def list_projects(
    request: Request,
    response: Response,
    status: Literal["active", "archived"] = Query(default="active"),
    q: str | None = Query(default=None, max_length=100),
    role: list[Literal["owner", "editor", "viewer"]] | None = Query(default=None),
    model_state: Literal["complete", "incomplete"] | None = Query(default=None),
    pdf_model_state: Literal["configured", "not_configured", "invalid"] | None = Query(default=None),
    sort: Literal["updated_desc", "updated_asc", "name_asc", "name_desc"] = Query(default="updated_desc"),
    derived_status: list[Literal["processing", "published", "draft", "deactivated"]] | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> list[Project]:
    require_menu_permission(list(context.grants), MENU_KNOWLEDGE_PROJECTS, PermissionAction.VIEW)
    _reject_repeated_singletons(request, ("status", "q", "model_state", "pdf_model_state", "sort", "offset", "limit"))
    if not context.visible_project_ids:
        response.headers["X-Total-Count"] = "0"
        return []

    conditions = [Project.id.in_(context.visible_project_ids), Project.status == status]
    normalized_query = q.strip() if q else ""
    if normalized_query:
        pattern = contains_pattern(normalized_query)
        conditions.append(
            or_(
                Project.name.ilike(pattern, escape="\\"),
                func.coalesce(Project.description, "").ilike(pattern, escape="\\"),
                _overview.owner_name_matches(pattern),  # CHG-495 UIRD-API-002 (M11): owner names too
            )
        )
    if role:
        role_conditions = []
        requested_roles = set(role)
        if "owner" in requested_roles:
            role_conditions.append(
                select(ProjectOwner.project_id)
                .where(ProjectOwner.project_id == Project.id, ProjectOwner.user_id == context.user_id)
                .exists()
            )
        member_roles = requested_roles - {"owner"}
        if member_roles:
            role_conditions.append(
                select(ProjectMember.project_id)
                .where(
                    ProjectMember.project_id == Project.id,
                    ProjectMember.user_id == context.user_id,
                    ProjectMember.project_role.in_(member_roles),
                )
                .exists()
            )
        conditions.append(or_(*role_conditions))
    model_complete, pdf_state = project_model_state_expressions(session)
    if model_state == "complete":
        conditions.append(model_complete)
    elif model_state == "incomplete":
        conditions.append(~model_complete)

    if pdf_model_state is not None:
        conditions.append(pdf_state == pdf_model_state)
    derived_status_column = _overview.derived_status_expression()
    if isinstance(derived_status, list) and derived_status:  # direct (non-HTTP) callers leave the Query default
        conditions.append(derived_status_column.in_(set(derived_status)))

    total = session.scalar(select(func.count()).select_from(Project).where(*conditions)) or 0
    response.headers["X-Total-Count"] = str(total)

    current_roles = (
        select(func.array_agg(ProjectMember.project_role))
        .where(ProjectMember.project_id == Project.id, ProjectMember.user_id == context.user_id)
        .correlate(Project)
        .scalar_subquery()
    )
    document_count = (
        select(func.count(Document.id))
        .where(Document.project_id == Project.id, Document.is_deleted.is_(False))
        .correlate(Project)
        .scalar_subquery()
    )
    published_version_count = (
        select(func.count(DocumentVersion.id))
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.project_id == Project.id,
            DocumentVersion.published_at.is_not(None),
            Document.is_deleted.is_(False),
        )
        .correlate(Project)
        .scalar_subquery()
    )
    document_activity = (
        select(func.max(Document.updated_at))
        .where(Document.project_id == Project.id, Document.is_deleted.is_(False))
        .correlate(Project)
        .scalar_subquery()
    )
    version_activity = (
        select(func.max(DocumentVersion.updated_at))
        .where(DocumentVersion.project_id == Project.id)
        .correlate(Project)
        .scalar_subquery()
    )
    last_activity = func.greatest(
        Project.updated_at,
        func.coalesce(document_activity, Project.updated_at),
        func.coalesce(version_activity, Project.updated_at),
    )
    archive_cleanup_status = (
        select(ProjectArchiveRun.status)
        .where(ProjectArchiveRun.project_id == Project.id)
        .order_by(ProjectArchiveRun.queued_at.desc(), ProjectArchiveRun.id.desc())
        .limit(1)
        .correlate(Project)
        .scalar_subquery()
    )
    owner_exists = (
        select(ProjectOwner.project_id)
        .where(ProjectOwner.project_id == Project.id, ProjectOwner.user_id == context.user_id)
        .exists()
    )
    order_by = {
        "updated_desc": (last_activity.desc(), Project.id.desc()),
        "updated_asc": (last_activity.asc(), Project.id.asc()),
        "name_asc": (func.lower(Project.name).asc(), Project.id.asc()),
        "name_desc": (func.lower(Project.name).desc(), Project.id.desc()),
    }[sort]
    rows = session.execute(
        select(
            Project,
            current_roles.label("current_user_project_roles"),
            document_count.label("document_count"),
            published_version_count.label("published_version_count"),
            last_activity.label("last_activity_at"),
            archive_cleanup_status.label("archive_cleanup_status"),
            owner_exists.label("is_owner"),
            model_complete.label("basic_models_ready"),
            pdf_state.label("pdf_model_state"),
            _overview.published_document_count_expression().label("published_document_count"),
            _overview.chunk_count_expression().label("chunk_count"),
            derived_status_column.label("derived_status"),
        )
        .where(*conditions)
        .order_by(*order_by)
        .offset(offset)
        .limit(limit)
    ).all()
    projects: list[Project] = []
    owners = _overview.project_owners(session, [row.Project.id for row in rows])
    # CHG-535 PERF535-003: every row's template operations in one batch instead of 2-3 queries per row
    operations = project_operations_map(session, [row.Project.id for row in rows], context.user_id)
    for row in rows:
        project = row.Project
        project.owners = owners[project.id]
        project.published_document_count = int(row.published_document_count or 0)
        project.chunk_count = int(row.chunk_count or 0)
        project.derived_status = row.derived_status
        project.document_count = int(row.document_count or 0)
        project.published_version_count = int(row.published_version_count or 0)
        project.last_activity_at = row.last_activity_at
        project.archive_cleanup_status = row.archive_cleanup_status
        projects.append(
            _project_response_projection(
                session,
                project,
                user_id=context.user_id,
                visible_project_ids=set(context.visible_project_ids),
                current_user_project_roles=set(row.current_user_project_roles or []),
                is_owner=bool(row.is_owner),
                model_configuration=("ready" if row.basic_models_ready else "incomplete", row.pdf_model_state),
                grants=context.grants,
                operations=operations[project.id],
            )
        )
    return projects


@router.get("/status-counts", response_model=ProjectStatusCounts)
def project_status_counts(context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ProjectStatusCounts:
    """CHG-495 UIRD-API-002: the visible projects per derived status and their published documents."""
    require_menu_permission(list(context.grants), MENU_KNOWLEDGE_PROJECTS, PermissionAction.VIEW)
    return ProjectStatusCounts(**_overview.status_counts(session, context.visible_project_ids))


@router.post("", response_model=ProjectResponse, status_code=201)
def create_project(
    payload: ProjectCreate,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> Project:
    require_menu_permission(list(context.grants), MENU_KNOWLEDGE_PROJECTS, PermissionAction.CREATE)
    llm_model_id, embedding_model_id, ocr_model_id, tagging_model_id = _resolve_models(
        session,
        llm_model_id=payload.llm_model_id,
        embedding_model_id=payload.embedding_model_id,
        ocr_model_id=payload.ocr_model_id,
        tagging_model_id=payload.tagging_model_id,
    )
    assignments: dict[UUID, str] = {}
    for member in payload.members:
        role = _validate_roles(member.roles)
        existing_role = assignments.get(member.user_id)
        if existing_role is not None and existing_role != role:
            raise AppError("invalid_project_role_cardinality", "Exactly one Project role is required", status_code=422)
        assignments[member.user_id] = role
    assignments[context.user_id] = "owner"
    user_ids = set(assignments)
    _validate_project_member_candidates(session, user_ids)

    now = datetime.now(UTC)
    project = Project(name=payload.name, description=payload.description, llm_model_id=llm_model_id, embedding_model_id=embedding_model_id, ocr_model_id=ocr_model_id, tagging_model_id=tagging_model_id, status="active", created_by=context.user_id, lock_version=1, created_at=now, updated_at=now)
    session.add(project)
    session.flush()
    for user_id, role in assignments.items():
        session.add(ProjectMember(project_id=project.id, user_id=user_id, project_role=role, created_at=now))
        if role == "owner":
            session.add(ProjectOwner(project_id=project.id, user_id=user_id, created_at=now))
    add_audit(session, actor_user_id=context.user_id, action="project.create", resource_type="project", resource_id=project.id, result="success", request_id=request.state.request_id, summary={"name": project.name, "member_count": len(assignments)})
    session.commit()
    session.refresh(project)
    return _project_response_projection(
        session,
        project,
        user_id=context.user_id,
        visible_project_ids={project.id},
        current_user_project_roles={assignments[context.user_id]},
        is_owner=True,
        grants=context.grants,
    )


@router.post("/model-change-impact", response_model=ProjectModelChangeImpactResponse)
def project_model_change_impact(payload: ProjectModelChangeImpactRequest, context: IdentityContext = Depends(get_identity_context),
                                session: Session = Depends(get_db)) -> ProjectModelChangeImpactResponse:
    """CHG-510 PMOD510-003: impacts the confirmation dialog lists before a project's models change.

    One project: its Project Owner or a System Management editor. Several projects: System Management editors only.
    A caller who neither sees the project nor manages the system gets 404 so the project's existence does not leak.
    """
    project_ids = list(dict.fromkeys(payload.project_ids))
    system_editor = has_system_permission(context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.EDIT)
    if not system_editor:
        if len(project_ids) > 1:
            raise AppError("system_management_permission_required", "Several projects need System Management edit permission", status_code=403)
        require_menu_permission(list(context.grants), MENU_KNOWLEDGE_PROJECTS, PermissionAction.VIEW)
        if project_ids[0] not in set(context.visible_project_ids):
            raise AppError("project_not_found", "Project was not found", status_code=404)
        _require_project_owner(session, project_ids[0], context.user_id)
    if payload.embedding_model_id is not None and len(project_ids) > 1:
        # CHG-511 REEMB511-010: the Embedding model changes one project at a time.
        raise AppError("embedding_change_single_project_only", "The Embedding model can be changed for one project at a time", status_code=422)
    proposed = {field: getattr(payload, field) for field in MODEL_FIELDS}
    visible = None if system_editor else set(context.visible_project_ids)
    items = []
    for project_id in project_ids:
        project = session.get(Project, project_id)
        if project is None:
            raise AppError("project_not_found", "Project was not found", status_code=404)
        items.append(model_change_impact(session, project, proposed, visible_project_ids=visible, actor_user_id=context.user_id))
    session.commit()  # CHG-610 RBEST610-001: a background estimate may have been queued
    return ProjectModelChangeImpactResponse(items=items)


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(project_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Project:
    project = _get_scoped_project(session, project_id, context)
    # Owners, counts and derived status for the response.
    for key, value in _overview.project_overview(session, project.id).items():  # CHG-495 UIRD-API-002
        setattr(project, key, value)
    return _project_response_projection(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids), grants=context.grants)


@router.put("/{project_id}", response_model=ProjectResponse)
def update_project(project_id: UUID, payload: ProjectUpdate, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Project:
    _get_scoped_project(session, project_id, context)
    _require_project_owner(session, project_id, context.user_id)
    project = session.scalar(select(Project).where(Project.id == project_id).with_for_update().execution_options(populate_existing=True))
    if project.lock_version != payload.lock_version:
        raise AppError("stale_project_version", "Project was changed by another request", status_code=409)
    changes = payload.model_dump(exclude_unset=True, exclude={"lock_version", "impact_acknowledged", "acknowledged_impacts", "embedding_rebuild_consent"})
    model_fields = set(MODEL_FIELDS)
    old_models = {field: getattr(project, field) for field in MODEL_FIELDS}
    if model_fields.intersection(changes):
        llm_model_id, embedding_model_id, ocr_model_id, tagging_model_id = _resolve_models(
            session,
            llm_model_id=changes.get("llm_model_id", project.llm_model_id),
            embedding_model_id=changes.get("embedding_model_id", project.embedding_model_id),
            ocr_model_id=changes.get("ocr_model_id", project.ocr_model_id),
            tagging_model_id=changes.get("tagging_model_id", project.tagging_model_id),
        )
        resolved_ids = {
            "llm_model_id": llm_model_id,
            "embedding_model_id": embedding_model_id,
            "ocr_model_id": ocr_model_id,
            "tagging_model_id": tagging_model_id,
        }
        for field in model_fields.intersection(changes):
            changes[field] = resolved_ids[field]
    rebuild_run = None
    if "embedding_model_id" in changes and changes["embedding_model_id"] != project.embedding_model_id:
        # CHG-511 REEMB511-001..010: an Embedding change rebuilds the vectors (or applies directly when there are none).
        rebuild_run = start_embedding_change(session, project=project, to_model=session.get(AIModel, changes.pop("embedding_model_id")),
            actor_user_id=context.user_id, consent=payload.embedding_rebuild_consent.model_dump() if payload.embedding_rebuild_consent else None,
            source="project_settings", request_id=request.state.request_id, visible_project_ids=set(context.visible_project_ids))
        changes_applied = {**changes, "embedding_model_id": project.embedding_model_id}
    else:
        changes_applied = changes
    for field, value in changes.items():
        setattr(project, field, value)
    changes = changes_applied
    project.lock_version += 1
    project.updated_at = datetime.now(UTC)
    summary: dict[str, object] = {"fields": sorted(changes)}
    if rebuild_run is not None:
        summary["embedding_rebuild_run_id"] = str(rebuild_run.id)
    # CHG-510 PMOD510-005: old and new model ids and the impact confirmation (D510-16).
    summary.update(model_change_audit(old_models, {field: changes[field] for field in model_fields.intersection(changes)},
                                      acknowledged=payload.impact_acknowledged, impacts=payload.acknowledged_impacts))
    add_audit(session, actor_user_id=context.user_id, action="project.update", resource_type="project", resource_id=project.id, result="success", request_id=request.state.request_id, summary=summary)
    session.commit()
    session.refresh(project)
    return _project_response_projection(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids), grants=context.grants)


@router.get("/{project_id}/embedding-rebuild", response_model=ProjectEmbeddingRebuildStatus)
def get_project_embedding_rebuild(project_id: UUID, context: IdentityContext = Depends(get_identity_context),
                                  session: Session = Depends(get_db)) -> ProjectEmbeddingRebuildStatus:
    """CHG-511 REEMB511-004/007: every project member can follow the rebuild of their project."""
    _get_scoped_project(session, project_id, context)
    latest = latest_run(session, project_id)
    return ProjectEmbeddingRebuildStatus(running=latest is not None and latest.status in ("queued", "running"),
                                         latest=run_view(session, latest))


@router.get("/{project_id}/retrieval-settings", response_model=ProjectRetrievalSettingsResponse)
def get_project_retrieval_settings(project_id: UUID, context: IdentityContext = Depends(get_identity_context),
                                   session: Session = Depends(get_db)) -> ProjectRetrievalSettingsResponse:
    """CHG-486 RERANK486-004: every project member sees the switch; only Project Owners change it here."""
    project = _get_scoped_project(session, project_id, context)
    return _retrieval_settings(session, project, can_edit=session.get(ProjectOwner, (project.id, context.user_id)) is not None)


def _retrieval_settings(session: Session, project: Project, *, can_edit: bool) -> ProjectRetrievalSettingsResponse:
    from app.domain.system_parameter_store import question_answering_settings
    qa = question_answering_settings(session)
    return ProjectRetrievalSettingsResponse(rerank_enabled=project.rerank_enabled, rerank_available=system_rerank_available(session, qa),
                                            can_edit=can_edit, retrieval_top_k=qa["retrieval_top_k"], retrieval_top_p=qa["retrieval_top_p"])


@router.patch("/{project_id}/retrieval-settings", response_model=ProjectRetrievalSettingsResponse)
def update_project_retrieval_settings(project_id: UUID, payload: ProjectRetrievalSettingsUpdate, request: Request,
                                      context: IdentityContext = Depends(get_identity_context),
                                      session: Session = Depends(get_db)) -> ProjectRetrievalSettingsResponse:
    """CHG-486 RERANK486-004 / PSET486-007: Project Owners only; administrators use System Management."""
    _get_scoped_project(session, project_id, context)
    _require_project_owner(session, project_id, context.user_id)
    project = session.scalar(select(Project).where(Project.id == project_id).with_for_update())
    available = system_rerank_available(session)
    if payload.rerank_enabled and not available:
        raise AppError("rerank_disabled_by_system", "Reranking is not enabled in the system settings", status_code=409)
    if project.rerank_enabled != payload.rerank_enabled:
        project.rerank_enabled = payload.rerank_enabled
        add_audit(session, actor_user_id=context.user_id, action="project.rerank.update", resource_type="project", resource_id=project.id,
                  result="success", request_id=request.state.request_id, summary={"rerank_enabled": payload.rerank_enabled, "source": "project_settings"})
    session.commit()
    return _retrieval_settings(session, project, can_edit=True)


@router.get("/{project_id}/archive-impact", response_model=ProjectArchiveImpactResponse)
def get_project_archive_impact(project_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ProjectArchiveImpactResponse:
    project, _ = _require_project_archive_authority(session, project_id, context)
    if project.status != "active":
        raise AppError("project_archived", "Archived projects cannot be archived again", status_code=409)
    return ProjectArchiveImpactResponse(**archive_impact(session, project))


@router.post("/{project_id}/archive", response_model=ProjectResponse)
def archive_project(project_id: UUID, payload: ProjectArchiveRequest, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Project:
    existing, is_owner = _require_project_archive_authority(session, project_id, context)
    if existing.status == "archived":
        if payload.confirmation_name != existing.name:
            raise AppError("project_confirmation_mismatch", "Project name confirmation does not match", status_code=422)
        existing.archive_cleanup_status = session.scalar(select(ProjectArchiveRun.status).where(ProjectArchiveRun.project_id == project_id).order_by(ProjectArchiveRun.queued_at.desc(), ProjectArchiveRun.id.desc()).limit(1))
        return _project_response_projection(session, existing, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids), is_owner=is_owner, grants=context.grants)
    project = begin_project_archive(session, project_id=project_id, actor_user_id=context.user_id, lock_version=payload.lock_version, confirmation_name=payload.confirmation_name, request_id=request.state.request_id)
    session.commit()
    session.refresh(project)
    project.archive_cleanup_status = "queued"
    return _project_response_projection(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids), is_owner=is_owner, grants=context.grants)


@router.delete("/{project_id}", response_model=ProjectResponse)
def legacy_archive_project(project_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Project:
    _require_project_archive_authority(session, project_id, context)
    raise AppError("archive_confirmation_required", "Use the archive confirmation endpoint", status_code=409)


@router.post("/{project_id}/archive-cleanup/retry", response_model=ProjectResponse)
def retry_archive_cleanup(project_id: UUID, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Project:
    project, is_owner = _require_project_archive_authority(session, project_id, context)
    if project.status != "archived":
        raise AppError("project_not_archived", "Only archived projects have cleanup runs", status_code=409)
    retry_project_archive_cleanup(session, project=project, actor_user_id=context.user_id, request_id=request.state.request_id)
    session.commit()
    session.refresh(project)
    project.archive_cleanup_status = "queued"
    return _project_response_projection(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids), is_owner=is_owner, grants=context.grants)


@router.get("/{project_id}/members", response_model=list[ProjectMemberResponse])
def list_project_members(project_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> list[ProjectMemberResponse]:
    _get_scoped_project(session, project_id, context)
    rows = session.execute(select(ProjectMember, User).join(User, User.id == ProjectMember.user_id).where(ProjectMember.project_id == project_id).order_by(User.display_name, ProjectMember.project_role)).all()
    grouped: dict[UUID, ProjectMemberResponse] = {}
    # CHG-514: each non-Owner member shows its role template (null on an editor/viewer row: the built-in one).
    builtins = {template.builtin_key: template for template in session.scalars(select(ProjectRoleTemplate).where(ProjectRoleTemplate.builtin_key.is_not(None)))}
    labels = template_labels(session, {membership.role_template_id for membership, _ in rows if membership.role_template_id})
    for membership, user in rows:
        existing = grouped.get(user.id)
        if existing is None:
            template = None if membership.project_role == "owner" else (labels.get(membership.role_template_id) if membership.role_template_id else builtins.get(membership.project_role))
            grouped[user.id] = ProjectMemberResponse(
                user_id=user.id,
                given_name=user.given_name,
                family_name=user.family_name,
                display_name=user.display_name,
                email=user.email,
                roles=[membership.project_role],
                role_template_id=template.id if template else None,
                role_template_name=template.name if template else None,
                role_template_builtin_key=template.builtin_key if template else None,
            )
        else:
            canonical = canonical_project_role(set(existing.roles) | {membership.project_role})
            existing.roles = [canonical] if canonical is not None else []
    return list(grouped.values())


@router.get("/{project_id}/member-candidates", response_model=ProjectMemberCandidatePage)
def list_project_member_candidates(
    project_id: UUID,
    q: str = Query(min_length=1, max_length=100),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=20),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectMemberCandidatePage:
    _get_scoped_project(session, project_id, context)
    _require_project_owner(session, project_id, context.user_id)
    result = _search_project_member_candidates(session, query=q, offset=offset, limit=limit)
    return ProjectMemberCandidatePage(
        items=[
            ProjectMemberCandidate(
                id=user.id,
                employee_id=user.employee_id,
                email=user.email,
                given_name=user.given_name,
                family_name=user.family_name,
                display_name=user.display_name,
                is_active=user.is_active,
            )
            for user in result.users
        ],
        total=result.total,
        offset=offset,
        limit=limit,
        ineligible_match_count=result.ineligible_match_count,
    )


@router.put("/{project_id}/members/{user_id}", response_model=list[ProjectMemberResponse])
def replace_project_member(project_id: UUID, user_id: UUID, payload: ProjectMemberUpdate, request: Request, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> list[ProjectMemberResponse]:
    project = _lock_project_for_member_mutation(session, project_id, context)
    if project.lock_version != payload.lock_version:
        raise AppError("stale_project_version", "Project was changed by another request", status_code=409)
    user = session.get(User, user_id)
    if user is None or not user.is_active:
        raise AppError("invalid_project_member", "Project member must be an active user", status_code=422)
    role = _validate_roles(payload.roles)
    _reject_protected_owner_mutation(session, project_id=project_id, target_user_id=user_id, actor_user_id=context.user_id)
    _validate_project_member_candidates(session, {user_id})
    previous_roles = set(
        session.scalars(
            select(ProjectMember.project_role).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
    )
    previous_role = canonical_project_role(previous_roles)
    # CHG-514 PROLE514-003: a non-Owner member gets a role template (the built-in one of its role by default).
    stored_role, template_id = member_assignment(session, role, payload.role_template_id)
    session.execute(delete(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id))
    session.execute(delete(ProjectOwner).where(ProjectOwner.project_id == project_id, ProjectOwner.user_id == user_id))
    now = datetime.now(UTC)
    session.add(ProjectMember(project_id=project_id, user_id=user_id, project_role=stored_role, role_template_id=template_id, created_at=now))
    if stored_role == "owner":
        session.add(ProjectOwner(project_id=project_id, user_id=user_id, created_at=now))
    project.lock_version += 1
    add_audit(session, actor_user_id=context.user_id, action="project.member.replace", resource_type="project", resource_id=project_id, result="success", request_id=request.state.request_id, summary={"user_id": str(user_id), "before_role": previous_role, "after_role": stored_role, "roles": [stored_role], "role_template_id": str(template_id) if template_id else None})
    session.commit()
    return list_project_members(project_id, context, session)


@router.delete("/{project_id}/members/{user_id}", response_model=ProjectResponse)
def remove_project_member(project_id: UUID, user_id: UUID, request: Request, lock_version: int = Query(ge=1), context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Project:
    project = _lock_project_for_member_mutation(session, project_id, context)
    if project.lock_version != lock_version:
        raise AppError("stale_project_version", "Project was changed by another request", status_code=409)
    _reject_protected_owner_mutation(session, project_id=project_id, target_user_id=user_id, actor_user_id=context.user_id)
    session.execute(delete(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id))
    session.execute(delete(ProjectOwner).where(ProjectOwner.project_id == project_id, ProjectOwner.user_id == user_id))
    project.lock_version += 1
    add_audit(session, actor_user_id=context.user_id, action="project.member.remove", resource_type="project", resource_id=project_id, result="success", request_id=request.state.request_id, summary={"user_id": str(user_id)})
    session.commit()
    session.refresh(project)
    return _project_response_projection(session, project, user_id=context.user_id, visible_project_ids=set(context.visible_project_ids), grants=context.grants)
