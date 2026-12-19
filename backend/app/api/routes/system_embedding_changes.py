"""CHG-511 REEMB511-011: System Management page that changes one project's Embedding model at a time.

Administrators with System Management view see every project and the current rebuild; System Management edit
starts a change without being a project member (Q511-7 B). The rules are the project settings page's rules:
consent and estimate (REEMB511-001/002), blocked while documents are in review or processing (REEMB511-009) and while
any rebuild runs (REEMB511-010).
"""
from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.schemas import EmbeddingRebuildConsent, EmbeddingRebuildRunResponse, ProjectModelChangeImpactItem
from app.core.errors import AppError
from app.db.models import AIModel, Document, Project
from app.db.session import get_db
from app.domain.embedding_rebuild import blocking_documents, open_run, run_view, start_embedding_change
from app.domain.project_access import resolve_project_models
from app.domain.project_model_changes import model_change_audit, model_change_impact
from app.security.context import IdentityContext, get_identity_context
from app.security.permissions import SYSTEM_PROJECT_SETTINGS, PermissionAction, require_system_permission
from app.services.audit import add_audit

router = APIRouter(prefix="/system/embedding-changes", tags=["system"])


class EmbeddingChangeModel(BaseModel):
    id: UUID
    name: str


class EmbeddingChangeProject(BaseModel):
    id: UUID
    name: str
    llm_model: EmbeddingChangeModel | None = None
    embedding_model: EmbeddingChangeModel | None = None
    document_count: int = 0
    documents_in_review: int = 0
    documents_processing: int = 0


class EmbeddingChangeOverview(BaseModel):
    current_run: EmbeddingRebuildRunResponse | None = None
    projects: list[EmbeddingChangeProject]


class EmbeddingChangeRequest(BaseModel):
    project_id: UUID
    embedding_model_id: UUID
    lock_version: int | None = Field(default=None, ge=1)
    embedding_rebuild_consent: EmbeddingRebuildConsent | None = None
    impact_acknowledged: bool | None = None
    acknowledged_impacts: list[str] = Field(default_factory=list, max_length=20)


class EmbeddingChangeResult(BaseModel):
    project_id: UUID
    embedding_model_id: UUID
    rebuild: EmbeddingRebuildRunResponse | None = None


@router.get("", response_model=EmbeddingChangeOverview)
def embedding_change_overview(context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> EmbeddingChangeOverview:
    require_system_permission(context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.VIEW)
    projects = list(session.scalars(select(Project).where(Project.status == "active").order_by(Project.name, Project.id)))
    model_ids = {value for project in projects for value in (project.llm_model_id, project.embedding_model_id) if value}
    models = {model.id: model for model in session.scalars(select(AIModel).where(AIModel.id.in_(model_ids)))} if model_ids else {}
    document_counts = dict(session.execute(select(Document.project_id, func.count()).where(Document.is_deleted.is_(False))
                                           .group_by(Document.project_id)).all())
    rows: list[EmbeddingChangeProject] = []
    for project in projects:
        reviews, processing = blocking_documents(session, project.id)
        rows.append(EmbeddingChangeProject(
            id=project.id, name=project.name,
            llm_model=_model(models.get(project.llm_model_id)), embedding_model=_model(models.get(project.embedding_model_id)),
            document_count=int(document_counts.get(project.id, 0)), documents_in_review=len(reviews), documents_processing=len(processing)))
    run = open_run(session)
    return EmbeddingChangeOverview(current_run=run_view(session, run), projects=rows)


@router.post("/impact", response_model=ProjectModelChangeImpactItem)
def embedding_change_impact(payload: EmbeddingChangeRequest, context: IdentityContext = Depends(get_identity_context),
                            session: Session = Depends(get_db)) -> ProjectModelChangeImpactItem:
    require_system_permission(context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.EDIT)
    project = _active_project(session, payload.project_id)
    item = ProjectModelChangeImpactItem(**model_change_impact(session, project, {"embedding_model_id": payload.embedding_model_id},
                                                              visible_project_ids=None, actor_user_id=context.user_id))
    session.commit()  # CHG-610 RBEST610-001: a background estimate may have been queued
    return item


@router.post("", response_model=EmbeddingChangeResult)
def change_project_embedding(payload: EmbeddingChangeRequest, request: Request, context: IdentityContext = Depends(get_identity_context),
                             session: Session = Depends(get_db)) -> EmbeddingChangeResult:
    require_system_permission(context.grants, SYSTEM_PROJECT_SETTINGS, PermissionAction.EDIT)
    project = session.scalar(select(Project).where(Project.id == payload.project_id).with_for_update())
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    if project.status != "active":
        raise AppError("project_archived", "Archived projects cannot be changed", status_code=409)
    if payload.lock_version is not None and payload.lock_version != project.lock_version:
        raise AppError("stale_project_version", "Project was changed by another request", status_code=409)
    if payload.embedding_model_id == project.embedding_model_id:
        raise AppError("embedding_model_unchanged", "The project already uses this Embedding model", status_code=422)
    # The same model rules as the project settings page (active model, Chat pairing).
    resolve_project_models(session, llm_model_id=project.llm_model_id, embedding_model_id=payload.embedding_model_id,
                           ocr_model_id=project.ocr_model_id, tagging_model_id=project.tagging_model_id)
    old = project.embedding_model_id
    run = start_embedding_change(session, project=project, to_model=session.get(AIModel, payload.embedding_model_id), actor_user_id=context.user_id,
        consent=payload.embedding_rebuild_consent.model_dump() if payload.embedding_rebuild_consent else None,
        source="system_management", request_id=request.state.request_id, visible_project_ids=None)
    project.lock_version += 1
    project.updated_at = datetime.now(UTC)
    summary: dict[str, object] = {"fields": ["embedding_model_id"], "source": "system_embedding_changes"}
    summary.update(model_change_audit({"embedding_model_id": old}, {"embedding_model_id": project.embedding_model_id},
                                      acknowledged=payload.impact_acknowledged, impacts=payload.acknowledged_impacts))
    if run is not None:
        summary["embedding_rebuild_run_id"] = str(run.id)
    add_audit(session, actor_user_id=context.user_id, action="project.update", resource_type="project", resource_id=project.id,
              result="success", request_id=request.state.request_id, summary=summary)
    session.commit()
    return EmbeddingChangeResult(project_id=project.id, embedding_model_id=project.embedding_model_id, rebuild=run_view(session, run))


def _active_project(session: Session, project_id: UUID) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    if project.status != "active":
        raise AppError("project_archived", "Archived projects cannot be changed", status_code=409)
    return project


def _model(model: AIModel | None) -> EmbeddingChangeModel | None:
    return EmbeddingChangeModel(id=model.id, name=model.name) if model is not None else None

