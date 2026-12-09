"""CHG-510 PRMT510-002/005/006: project-scope Chat and Tagging prompts.

The project's Owner creates, versions, activates and deactivates them; every project member may read them;
anyone outside the project gets 404 so the project's existence does not leak. System Management reads them
(read only) through /system-prompts (D510-03).
"""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.routes.system_prompts import _add_version, _audit_summary, _find_prompt, _prompt_response, _validate_content
from app.api.schemas import (SystemPromptActivatePayload, SystemPromptPreviewRequest, SystemPromptPreviewResponse,
                             SystemPromptResponse, SystemPromptTrialRequest, SystemPromptTrialResponse, SystemPromptVersionCreate)
from app.core.errors import AppError
from app.db.models import Project, SystemPrompt, SystemPromptVersion
from app.db.session import get_db
from app.domain.project_access import require_project_owner
from app.domain.prompt_workbench import preview_body, resolve_preview, run_trial, select_prompt_model
from app.security.context import IdentityContext, get_identity_context
from app.security.permissions import MENU_KNOWLEDGE_PROJECTS, PermissionAction, require_menu_permission
from app.services.audit import add_audit

router = APIRouter(prefix="/projects/{project_id}/system-prompts", tags=["projects"])
ProjectPromptType = Literal["Chat", "Tagging"]


def _member_project(session: Session, project_id: UUID, context: IdentityContext) -> Project:
    require_menu_permission(list(context.grants), MENU_KNOWLEDGE_PROJECTS, PermissionAction.VIEW)
    project = session.get(Project, project_id) if project_id in set(context.visible_project_ids) else None
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    if project.status == "archived":
        raise AppError("project_archived", "Archived projects cannot be opened or used", status_code=409)
    from app.domain.embedding_rebuild import guard_request
    # A write request is refused while the project's vectors are rebuilt.
    guard_request(session, project.id)  # CHG-511 REEMB511-004
    return project


def _owner_project(session: Session, project_id: UUID, context: IdentityContext) -> Project:
    project = _member_project(session, project_id, context)
    require_project_owner(session, project_id, context.user_id)
    return project


@router.get("", response_model=list[SystemPromptResponse])
def list_project_prompts(project_id: UUID, context: IdentityContext = Depends(get_identity_context),
                         session: Session = Depends(get_db)) -> list[SystemPromptResponse]:
    _member_project(session, project_id, context)
    prompts = session.scalars(select(SystemPrompt).where(SystemPrompt.prompt_scope == "project", SystemPrompt.project_id == project_id)
                              .order_by(SystemPrompt.model_type))
    return [_prompt_response(session, prompt) for prompt in prompts]


@router.put("/{model_type}", response_model=SystemPromptResponse)
def save_project_prompt(project_id: UUID, model_type: ProjectPromptType, payload: SystemPromptVersionCreate, request: Request,
                        context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> SystemPromptResponse:
    """Save a new version (the first save creates the project prompt)."""
    _owner_project(session, project_id, context)
    _validate_content(payload.content, allow_blank=not payload.is_active)
    prompt = session.scalar(select(SystemPrompt).where(SystemPrompt.prompt_scope == "project", SystemPrompt.project_id == project_id,
                                                       SystemPrompt.model_type == model_type).with_for_update())
    created = prompt is None
    if prompt is None:
        prompt = SystemPrompt(prompt_scope="project", model_type=model_type, project_id=project_id, is_active=payload.is_active,
                              created_by=context.user_id, updated_by=context.user_id)
        session.add(prompt)
        session.flush()
    else:
        prompt.updated_by = context.user_id
        prompt.lock_version += 1
    version = _add_version(session, prompt, payload, context.user_id, request.state.request_id)
    prompt.current_version_id = version.id
    prompt.is_active = payload.is_active
    add_audit(session, actor_user_id=context.user_id, action="system_prompt.project.upsert", resource_type="system_prompt",
              resource_id=prompt.id, result="success", request_id=request.state.request_id,
              summary={**_audit_summary(prompt, version), "created": created})
    session.commit()
    return _prompt_response(session, prompt)


@router.post("/{model_type}/activate", response_model=SystemPromptResponse)
def activate_project_prompt(project_id: UUID, model_type: ProjectPromptType, payload: SystemPromptActivatePayload, request: Request,
                            context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> SystemPromptResponse:
    _owner_project(session, project_id, context)
    prompt = _existing(session, project_id, model_type)
    version_id = payload.version_id or prompt.current_version_id
    version = session.get(SystemPromptVersion, version_id) if version_id else None
    if version is None or version.prompt_id != prompt.id:
        raise AppError("system_prompt_version_not_found", "System prompt version was not found", status_code=404)
    _validate_content(version.content)
    session.execute(update(SystemPromptVersion).where(SystemPromptVersion.prompt_id == prompt.id).values(is_active=False))
    version.is_active = True
    prompt.current_version_id = version.id
    prompt.is_active = True
    prompt.updated_by = context.user_id
    prompt.lock_version += 1
    add_audit(session, actor_user_id=context.user_id, action="system_prompt.activate", resource_type="system_prompt",
              resource_id=prompt.id, result="success", request_id=request.state.request_id, summary=_audit_summary(prompt, version))
    session.commit()
    return _prompt_response(session, prompt)


@router.post("/{model_type}/deactivate", response_model=SystemPromptResponse)
def deactivate_project_prompt(project_id: UUID, model_type: ProjectPromptType, request: Request,
                              context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> SystemPromptResponse:
    _owner_project(session, project_id, context)
    prompt = _existing(session, project_id, model_type)
    prompt.is_active = False
    prompt.updated_by = context.user_id
    prompt.lock_version += 1
    session.execute(update(SystemPromptVersion).where(SystemPromptVersion.prompt_id == prompt.id).values(is_active=False))
    current = session.get(SystemPromptVersion, prompt.current_version_id) if prompt.current_version_id else None
    add_audit(session, actor_user_id=context.user_id, action="system_prompt.deactivate", resource_type="system_prompt",
              resource_id=prompt.id, result="success", request_id=request.state.request_id, summary=_audit_summary(prompt, current))
    session.commit()
    return _prompt_response(session, prompt)


@router.post("/preview", response_model=SystemPromptPreviewResponse)
def preview_project_prompt(project_id: UUID, payload: SystemPromptPreviewRequest, context: IdentityContext = Depends(get_identity_context),
                           session: Session = Depends(get_db)) -> SystemPromptPreviewResponse:
    """PRMT510-005: members see what this project's model receives; only a project-layer draft is accepted here."""
    project = _member_project(session, project_id, context)
    _require_project_draft(payload)
    model = select_prompt_model(session, model_type=payload.model_type, model_id=payload.model_id, project=project)
    resolution = resolve_preview(session, model_type=payload.model_type, model=model, project=project,
                                 draft_scope=payload.draft_scope, draft_content=payload.draft_content)
    return SystemPromptPreviewResponse(**preview_body(resolution, model_type=payload.model_type, model=model, project=project,
                                                      draft_scope=payload.draft_scope))


@router.post("/trial", response_model=SystemPromptTrialResponse)
def trial_project_prompt(project_id: UUID, payload: SystemPromptTrialRequest, request: Request,
                         context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> SystemPromptTrialResponse:
    """PRMT510-006: the Project Owner tries a project-layer draft once; nothing is written except usage."""
    project = _owner_project(session, project_id, context)
    _require_project_draft(payload)
    model = select_prompt_model(session, model_type=payload.model_type, model_id=payload.model_id, project=project)
    resolution = resolve_preview(session, model_type=payload.model_type, model=model, project=project,
                                 draft_scope=payload.draft_scope, draft_content=payload.draft_content)
    result = run_trial(session, request.app.state.settings, model_type=payload.model_type, model=model, project=project,
                       resolution=resolution, question=payload.question, text=payload.text, answer=payload.answer,
                       expected_answer=payload.expected_answer, actor_user_id=context.user_id,
                       correlation_id=getattr(request.state, "request_id", None))
    return SystemPromptTrialResponse(**result)


def _require_project_draft(payload: SystemPromptPreviewRequest) -> None:
    if payload.model_type not in ("Chat", "Tagging"):
        raise AppError("invalid_prompt_model_type", "Project prompts are only supported for Chat and Tagging", status_code=422)
    if payload.draft_scope not in (None, "project"):
        raise AppError("invalid_prompt_scope", "Only the project layer can be drafted here", status_code=422)
    if payload.project_id is not None:
        raise AppError("invalid_prompt_scope", "The project comes from the path", status_code=422)


def _existing(session: Session, project_id: UUID, model_type: str) -> SystemPrompt:
    prompt = _find_prompt(session, prompt_scope="project", model_type=model_type, model_id=None, project_id=project_id)
    if prompt is None:
        raise AppError("system_prompt_not_found", "System prompt was not found", status_code=404)
    session.refresh(prompt, with_for_update=True)
    return prompt
