"""CHG-510 PMOD510-002..005: what changing a project's models affects, and how the change is audited."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AIModel, PipelineRun, Project, SystemPrompt, ValidationRun
from app.domain.project_access import chat_accepts_embedding

MODEL_FIELDS = ("llm_model_id", "embedding_model_id", "ocr_model_id", "tagging_model_id")
FIELD_KIND = {"llm_model_id": "chat", "embedding_model_id": "embedding", "ocr_model_id": "ocr", "tagging_model_id": "tagging"}
# D510-17: providers that send data to an outside cloud service; ollama, vllm and custom count as self-hosted.
EXTERNAL_PROVIDERS = {"openai", "gemini", "claude", "anthropic"}
VALIDATION_RESULT_STATUSES = ("completed", "partial_failed")


def is_external_provider(model: AIModel | None) -> bool:
    return model is not None and (model.provider or "").strip().lower() in EXTERNAL_PROVIDERS


def endpoint_host(model: AIModel | None) -> str | None:
    if model is None:
        return None
    config = model.config if isinstance(model.config, dict) else {}
    for candidate in (model.endpoint, config.get("base_url"), config.get("endpoint")):
        if candidate:
            host = urlparse(str(candidate)).hostname
            if host:
                return host
    return None


def model_change_audit(old: dict[str, UUID | None], new: dict[str, UUID | None], *,
                       acknowledged: bool | None, impacts: list[str]) -> dict[str, Any]:
    """PMOD510-005: old and new model ids per changed field plus the impact confirmation; no secrets or prompt text."""
    changed = sorted(field for field in MODEL_FIELDS if field in new and old.get(field) != new.get(field))
    if not changed:
        return {}
    summary: dict[str, Any] = {
        "model_changes": {field: {"old": str(old[field]) if old.get(field) else None,
                                  "new": str(new[field]) if new.get(field) else None} for field in changed},
        "impact_acknowledged": bool(acknowledged),
        "acknowledged_impacts": list(dict.fromkeys(impacts)) if acknowledged else [],
    }
    if not acknowledged:
        summary["acknowledgement_source"] = "api_without_acknowledgement"
    return summary


def model_change_impact(session: Session, project: Project, proposed: dict[str, UUID | None], *,
                        visible_project_ids: set[UUID] | None = None, actor_user_id: UUID | None = None) -> dict[str, Any]:
    """PMOD510-003: the impacts the confirmation dialog lists for one project and one proposed model set."""
    current = {field: getattr(project, field) for field in MODEL_FIELDS}
    target = {field: proposed.get(field) or current[field] for field in MODEL_FIELDS}
    changed = [field for field in MODEL_FIELDS if proposed.get(field) is not None and proposed[field] != current[field]]
    ids = {value for value in (*current.values(), *target.values()) if value}
    models = {model.id: model for model in session.scalars(select(AIModel).where(AIModel.id.in_(ids)))} if ids else {}
    impacts: list[str] = []
    external: list[dict[str, Any]] = []
    for field in changed:
        kind = FIELD_KIND[field]
        impacts.append(f"{kind}_change")
        old_model, new_model = models.get(current[field]), models.get(target[field])
        if is_external_provider(new_model) and not is_external_provider(old_model):
            provider = (new_model.provider or "").strip().lower()
            impacts.append(f"external_provider:{provider}")
            external.append({"field": field, "provider": provider, "endpoint_host": endpoint_host(new_model)})
        elif new_model is not None and not is_external_provider(new_model) and (new_model.provider or "").strip().lower() == "custom":
            # D510-17: a Custom endpoint may be a cloud service; show its host so the user can judge.
            external.append({"field": field, "provider": "custom", "endpoint_host": endpoint_host(new_model)})
    chat_model, embedding_model = models.get(target["llm_model_id"]), models.get(target["embedding_model_id"])
    compatible = chat_model is not None and embedding_model is not None and chat_accepts_embedding(chat_model, embedding_model)
    has_model_prompt = False
    if "llm_model_id" in changed and target["llm_model_id"]:
        has_model_prompt = session.scalar(select(func.count()).select_from(SystemPrompt).where(
            SystemPrompt.prompt_scope == "model", SystemPrompt.model_id == target["llm_model_id"],
            SystemPrompt.model_type == "Chat", SystemPrompt.is_active.is_(True))) > 0
        if has_model_prompt:
            impacts.append("chat_model_prompt")
    processing = session.scalar(select(func.count()).select_from(PipelineRun).where(
        PipelineRun.project_id == project.id, PipelineRun.status.in_(("queued", "running")))) or 0
    validations = session.scalar(select(func.count()).select_from(ValidationRun).where(
        ValidationRun.project_id == project.id, ValidationRun.status.in_(VALIDATION_RESULT_STATUSES))) or 0
    if changed and processing:
        impacts.append("processing_documents")
    if changed and validations:
        impacts.append("validation_rerun")
    rebuild = None
    if "embedding_model_id" in changed and embedding_model is not None:
        # CHG-511 REEMB511-001/002/009/010: the rebuild an Embedding change needs.
        from app.domain.embedding_rebuild import rebuild_plan
        rebuild = rebuild_plan(session, project, embedding_model, visible_project_ids=visible_project_ids, actor_user_id=actor_user_id)
    return {
        "embedding_rebuild": rebuild,
        "project_id": project.id,
        "project_name": project.name,
        "changed": [FIELD_KIND[field] for field in changed],
        "impacts": impacts,
        "external_services": external,
        "chat_embedding_compatible": compatible,
        "new_chat_model_has_prompt": has_model_prompt,
        "processing_document_count": processing,
        "validation_result_count": validations,
    }
