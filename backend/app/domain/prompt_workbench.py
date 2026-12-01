"""CHG-510 PRMT510-005/006: preview the assembled system prompt and try a draft against a real model.

A trial calls the model once with the unsaved draft. It never writes a chat record or tags; the model
call is still recorded as usage (`prompt_trial`) so cost stays traceable (D510-09).
"""
from __future__ import annotations

import json
from time import perf_counter
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import AIModel, Project
from app.domain.system_prompts import EDITABLE_PROMPT_SCOPES, PromptDraft, SystemPromptResolution, resolve_system_prompt

TRIAL_USAGE_PURPOSE = "prompt_trial"
TRIAL_SOURCE_CHANNEL = "prompt_trial"
PROJECT_MODEL_FIELD = {"Chat": "llm_model_id", "Tagging": "tagging_model_id"}


def select_prompt_model(session: Session, *, model_type: str, model_id: UUID | None, project: Project | None) -> AIModel | None:
    """The model a preview or trial uses: the one named, else the project's, else the system default of that type."""
    if model_id is not None:
        model = session.get(AIModel, model_id)
        if model is None or model.deleted_at is not None:
            raise AppError("model_not_found", "Model was not found", status_code=404)
        if model.model_type != model_type:
            raise AppError("system_prompt_model_type_mismatch", "System prompt model type must match the target model", status_code=422)
        return model
    field = PROJECT_MODEL_FIELD.get(model_type)
    if project is not None and field and getattr(project, field):
        model = session.get(AIModel, getattr(project, field))
        if model is not None and model.is_active and model.deleted_at is None and model.model_type == model_type:
            return model
    return session.scalar(select(AIModel).where(AIModel.model_type == model_type, AIModel.is_active.is_(True),
                                                AIModel.is_default.is_(True), AIModel.deleted_at.is_(None)).limit(1))


def resolve_preview(session: Session, *, model_type: str, model: AIModel | None, project: Project | None,
                    draft_scope: str | None, draft_content: str | None) -> SystemPromptResolution:
    draft = None
    if draft_scope is not None:
        if draft_scope not in EDITABLE_PROMPT_SCOPES:
            raise AppError("invalid_prompt_scope", "Draft scope must be global, model or project", status_code=422)
        if draft_scope == "model" and model is None:
            raise AppError("system_prompt_model_required", "Model-specific drafts require a model", status_code=422)
        if draft_scope == "project" and project is None:
            raise AppError("project_required", "Project drafts require a project", status_code=422)
        draft = PromptDraft(scope=draft_scope, content=draft_content or "")
    return resolve_system_prompt(session, model=model, model_type=model_type,
                                 project_id=project.id if project is not None else None, draft=draft)


def preview_body(resolution: SystemPromptResolution, *, model_type: str, model: AIModel | None,
                 project: Project | None, draft_scope: str | None) -> dict[str, Any]:
    layers = []
    for layer, (source, content) in zip(resolution.layers, resolution.blocks):
        layers.append({
            "source": source,
            "order": layer.order,
            "version_id": layer.version_id,
            "content": content,
            "content_length": layer.content_length,
            "content_hash": layer.content_hash,
            "editable": source in EDITABLE_PROMPT_SCOPES,
            "is_draft": source == draft_scope,
        })
    return {
        "model_type": model_type,
        "model_id": model.id if model is not None else None,
        "model_name": model.name if model is not None else None,
        "project_id": project.id if project is not None else None,
        "content": resolution.content,
        "content_length": len(resolution.content),
        "content_hash": resolution.content_hash,
        "layers": layers,
    }


def run_trial(session: Session, settings: Settings, *, model_type: str, model: AIModel | None, project: Project | None,
              resolution: SystemPromptResolution, question: str | None, text: str | None, answer: str | None,
              expected_answer: str | None, actor_user_id: UUID | None, correlation_id: str | None) -> dict[str, Any]:
    from app.domain.ai_provider import evaluate_rag_answer, generate_knowledge_tags, generate_rag_answer
    from app.domain.model_usage import record_model_usage

    if model is None or not model.is_active:
        raise AppError("prompt_trial_model_required", f"An active {model_type} model is required for a trial", status_code=409)
    result: dict[str, Any] = {"model_type": model_type, "model_id": model.id, "model_name": model.name,
                              "answer": None, "citations": [], "tags": [], "score": None, "reason": None,
                              "token_usage": None, "model_called": False,
                              "system_prompt_layers": resolution.metadata()}
    citations = []
    if model_type == "Chat":
        if project is None or not (question or "").strip():
            raise AppError("prompt_trial_input_required", "A Chat trial needs a project and a question", status_code=422)
        from app.domain.project_retrieval import _resolve_retrieval_scope, _search_published_chunks
        from app.domain.retrieval_tuning import resolve_retrieval_tuning
        _manifests, _manifest_ids, version_ids = _resolve_retrieval_scope(session, project.id, None)
        tuning = resolve_retrieval_tuning(session, project.id)
        citations = _search_published_chunks(session, project.id, version_ids, question.strip(), tuning,
                                             source_channel=TRIAL_SOURCE_CHANNEL, actor_user_id=actor_user_id)
        result["citations"] = citations
        if not citations:
            # Same as a real question: no usable source means no model call.
            result["answer"] = generate_rag_answer(question=question, citations=[], model=model, settings=settings, system_prompt=resolution).answer
            return result
    elif model_type == "Tagging":
        if not (text or "").strip():
            raise AppError("prompt_trial_input_required", "A Tagging trial needs text", status_code=422)
    elif model_type == "Judge":
        if not (question or "").strip():
            raise AppError("prompt_trial_input_required", "A Judge trial needs a question", status_code=422)
    started = perf_counter()
    try:
        if model_type == "Chat":
            provider = generate_rag_answer(question=question.strip(), citations=citations, model=model, settings=settings, system_prompt=resolution)
            result["answer"], usage = provider.answer, provider.token_usage
        elif model_type == "Tagging":
            provider = generate_knowledge_tags(text=text, model=model, max_tags=5, settings=settings, system_prompt=resolution, allow_empty=True)
            result["tags"], usage = json.loads(provider.answer), provider.token_usage
        else:
            judged = evaluate_rag_answer(question=question.strip(), answer=answer, expected_answer=expected_answer, expected_keywords=None,
                                         citations=[], model=model, settings=settings, system_prompt=resolution)
            result["score"], result["reason"], usage = judged.score, judged.reason, judged.token_usage
    except AppError as exc:
        record_model_usage(session, model=model, usage_purpose=TRIAL_USAGE_PURPOSE, source_channel=TRIAL_SOURCE_CHANNEL,
                           status="failed", error_code=exc.code, latency_ms=_elapsed(started),
                           project_id=project.id if project is not None else None, actor_user_id=actor_user_id,
                           correlation_id=correlation_id, metadata={"prompt_model_type": model_type})
        session.commit()
        raise
    record_model_usage(session, model=model, usage_purpose=TRIAL_USAGE_PURPOSE, source_channel=TRIAL_SOURCE_CHANNEL,
                       status="success", token_usage=usage, latency_ms=_elapsed(started),
                       project_id=project.id if project is not None else None, actor_user_id=actor_user_id,
                       correlation_id=correlation_id, metadata={"prompt_model_type": model_type,
                                                                "system_prompt_content_hash": resolution.content_hash})
    session.commit()
    result["token_usage"], result["model_called"] = usage, True
    return result


def _elapsed(started: float) -> int:
    return max(0, int((perf_counter() - started) * 1000))
