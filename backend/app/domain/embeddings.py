from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.integrations.provider_http import (ProviderRejectedError, ProviderUnavailableError, post_provider_json, provider_client, provider_retry,
                                            retry_policy_for, verify_tls_setting)
from app.core.errors import AppError, error_code
from app.domain.model_credentials import MODEL_CREDENTIAL_ERRORS, resolve_model_credential
from app.db.models import AIModel, Chunk, DocumentVersion, EmbeddingBuild, EmbeddingBuildVector, EmbeddingProfile, Project
from app.domain.model_usage import record_model_usage, record_query_embedding_usage, record_reconciliation_embedding_usage
from app.domain.retrieval_text import embedding_content_hash, provisional_retrieval_hash
from app.domain.tokenization import UnicodeTokenCounter
from app.domain.vector_checksum import normalize_vector, stored_vector_matches


@dataclass(frozen=True)
class EmbeddingBatch:
    model: AIModel
    profile: EmbeddingProfile
    vectors: list[list[float]]
    usage: dict[str, Any]
    build: EmbeddingBuild
    adapter_source: str = "openai-compatible-embedding-adapter"


def embed_chunks(
    session: Session,
    *,
    project: Project,
    version: DocumentVersion,
    chunks: list[Chunk],
    settings: Settings | None = None,
    durable_reconciliation: bool = False,
) -> EmbeddingBatch:
    if not chunks:
        raise AppError("embedding_chunks_required", "No chunks are available for embedding", status_code=409)
    model = _active_embedding_model(session, project, version)
    existing_profile = session.get(EmbeddingProfile, version.embedding_profile_id) if version.embedding_profile_id else None
    texts = [resolve_embedding_retrieval_text(chunk, model=model, profile=existing_profile) for chunk in chunks]
    exact_counter = _validate_integrity_inputs(model, version, chunks, texts, settings or get_settings())
    content_fingerprint = _content_fingerprint(model, chunks, texts)
    existing = _completed_build(session, version, content_fingerprint)
    if existing is not None:
        return _load_embedding_batch(session, model, version, chunks, existing, texts=texts)
    if durable_reconciliation:
        return _embed_reconciliation_chunks(session, project, version, model, chunks, texts,
                                            exact_counter, content_fingerprint, settings or get_settings())
    requests: list[EmbeddingRequest] = []
    try:
        vectors, usage = request_embeddings(model, settings or get_settings(), texts, counter=exact_counter, requests=requests)
    except AppError:
        record_build_requests(session, model, requests, usage_purpose="embedding_build", source_channel="pipeline",
                              project_id=project.id, document_id=version.document_id, version_id=version.id)
        raise
    profile = _profile_for_vectors(session, model, version, vectors, chunks=chunks)
    _bind_chunk_vectors(model, profile, version.id, chunks, vectors, texts, counter=exact_counter)
    version.embedding_model_id = model.id
    version.embedding_profile_id = profile.id
    build = _persist_embedding_build(session, model, profile, version, chunks, texts, vectors, content_fingerprint, usage)
    record_build_requests(session, model, requests, usage_purpose="embedding_build", source_channel="pipeline",
                          project_id=project.id, document_id=version.document_id, version_id=version.id,
                          metadata={"embedding_build_id": str(build.id)})
    return EmbeddingBatch(model=model, profile=profile, vectors=vectors, usage=usage, build=build)


def _embed_reconciliation_chunks(session, project, version, model, chunks, texts, counter, fingerprint, settings):
    from app.domain.embedding_attempts import begin_embedding_attempt, mark_embedding_dispatched, finish_embedding_attempt, UNKNOWN_CODE
    from app.domain.chunk_artifacts import lock_chunk_write_scope, _active_chunks
    slices = embedding_request_slices(texts, counter)
    attempt = begin_embedding_attempt(session, project, version, model, fingerprint, request_count=len(slices))
    event_id = UUID(attempt["attempt_id"])
    version_id = version.id
    chunk_ids = [chunk.id for chunk in chunks]
    requests: list[EmbeddingRequest] = []
    dispatched = False
    def before_dispatch():
        nonlocal dispatched
        mark_embedding_dispatched(session, version, model, attempt, chunk_ids)
        dispatched = True
    usage_scope = {"model": model, "project_id": project.id, "document_id": version.document_id,
                   "document_version_id": version_id, "created_at": datetime.fromisoformat(attempt["started_at"])}
    try:
        vectors, usage = request_embeddings(model, settings, texts, slices=slices, requests=requests, before_dispatch=before_dispatch)
    except Exception as exc:
        code = error_code(exc, UNKNOWN_CODE)
        unknown = code in {"embedding_adapter_unavailable", UNKNOWN_CODE}
        code = UNKNOWN_CODE if unknown else code
        attempted = dispatched
        phase = "unknown" if unknown else "failed"
        try:
            requests = requests or [EmbeddingRequest(0, len(chunks))]
            for index, request in enumerate(requests):
                failed = index == len(requests) - 1
                record_reconciliation_embedding_usage(**usage_scope, event_id=embedding_request_event_id(event_id, index),
                    status="failed" if failed else "success", chunk_count=request.size,
                    vector_count=None if failed else request.size, error_code=code if failed else None,
                    attempted=attempted if failed else True, token_usage=request.usage or (None if failed else {}),
                    latency_ms=request.latency_ms, attempt_number=request.attempts)
        except AppError as usage_error:
            phase, code = "usage_unconfirmed", usage_error.code
        session.rollback()
        if finish_embedding_attempt(session, version_id, attempt, phase, error_code=code):
            session.commit()
        raise AppError(code, "Embedding attempt stopped; do not automatically replay", status_code=503 if unknown or phase == "usage_unconfirmed" else 409,
                       details={"automatic_retry_allowed": False}) from None
    try:
        for index, request in enumerate(requests):
            record_reconciliation_embedding_usage(**usage_scope, event_id=embedding_request_event_id(event_id, index),
                status="success", chunk_count=request.size, vector_count=request.size, token_usage=request.usage,
                latency_ms=request.latency_ms, attempt_number=request.attempts)
    except AppError as exc:
        session.rollback()
        if finish_embedding_attempt(session, version_id, attempt, "usage_unconfirmed", error_code=exc.code):
            session.commit()
        raise
    try:
        current_project, document, current = lock_chunk_write_scope(session, version, allow_pending_attempt=True)
        session.refresh(model)
        if (current is None or current_project is None or document is None or current_project.status != "active"
            or document.is_deleted or document.status == "deleted" or current.lock_version != attempt["revision"]
            or current_project.work_generation != attempt["project_generation"]
            or model.config_version != attempt["model_config_version"] or not model.is_active or model.deleted_at is not None
            or [chunk.id for chunk in _active_chunks(session, version_id)] != chunk_ids):
            raise AppError(UNKNOWN_CODE, "Embedding scope changed before result persistence", status_code=409)
        profile = _profile_for_vectors(session, model, current, vectors, chunks=chunks)
        _bind_chunk_vectors(model, profile, current.id, chunks, vectors, texts, counter=counter)
        current.embedding_model_id, current.embedding_profile_id = model.id, profile.id
        build = _persist_embedding_build(session, model, profile, current, chunks, texts, vectors, fingerprint, usage)
        if not finish_embedding_attempt(session, version_id, attempt, "completed", build_id=build.id):
            raise AppError(UNKNOWN_CODE, "Embedding result fence changed", status_code=409)
        session.commit()
    except Exception:
        session.rollback()
        if finish_embedding_attempt(session, version_id, attempt, "unknown", error_code=UNKNOWN_CODE):
            session.commit()
        raise AppError(UNKNOWN_CODE, "Paid result persistence is unconfirmed; do not replay", status_code=503,
                       details={"automatic_retry_allowed": False}) from None
    return EmbeddingBatch(model=model, profile=profile, vectors=vectors, usage=usage, build=build)


def embed_content_chunks(
    session: Session, *, project: Project, version: DocumentVersion, chunks: list[Chunk],
    reusable: dict[str, list[float]], settings: Settings, durable_usage: bool = False,
) -> EmbeddingBatch:
    """Bind a complete new build, submitting only missing exact inputs.

    CHG-520 USE520-001: with ``durable_usage`` the provider usage is committed on its own as soon as the provider
    answers (success or failure); a failure then carries ``details["usage_recorded"] = True``."""
    model = _active_embedding_model(session, project, version)
    profile = session.get(EmbeddingProfile, version.embedding_profile_id) if version.embedding_profile_id else None
    texts = [resolve_embedding_retrieval_text(chunk, model=model, profile=profile) for chunk in chunks]
    exact_counter = _validate_integrity_inputs(model, version, chunks, texts, settings)
    fingerprint = _content_fingerprint(model, chunks, texts)
    existing = _completed_build(session, version, fingerprint)
    if existing is not None:
        return _load_embedding_batch(session, model, version, chunks, existing, texts=texts)
    keys = [embedding_reuse_key(model, chunk, value, profile) for chunk, value in zip(chunks, texts, strict=True)]
    missing = [index for index, key in enumerate(keys) if key not in reusable]
    usage: dict[str, Any] = {"reused_vectors": len(chunks) - len(missing), "new_vectors": len(missing), "config_version": model.config_version}
    new_vectors: dict[int, list[float]] = {}
    if missing:
        requests: list[EmbeddingRequest] = []
        scope = {"usage_purpose": "embedding_build", "source_channel": "pipeline", "project_id": project.id,
                 "document_id": version.document_id, "version_id": version.id}
        try:
            values, provider_usage = request_embeddings(model, settings, [texts[index] for index in missing],
                                                        counter=exact_counter, requests=requests)
        except AppError as exc:
            record_build_requests(session, model, requests, **scope, independent=durable_usage)
            if durable_usage:
                exc.details["usage_recorded"] = True
            raise
        new_vectors = dict(zip(missing, values, strict=True))
        reuse_usage = dict(usage)
        usage.update(provider_usage)
        record_build_requests(session, model, requests, **scope, base_usage=reuse_usage, independent=durable_usage)
    vectors = [new_vectors[index] if index in new_vectors else reusable[key] for index, key in enumerate(keys)]
    profile = _profile_for_vectors(session, model, version, vectors, chunks=chunks)
    _bind_chunk_vectors(model, profile, version.id, chunks, vectors, texts, counter=exact_counter, estimate_missing=False)
    version.embedding_model_id, version.embedding_profile_id = model.id, profile.id
    build = _persist_embedding_build(session, model, profile, version, chunks, texts, vectors, fingerprint, usage)
    return EmbeddingBatch(model=model, profile=profile, vectors=vectors, usage=usage, build=build)


def embedding_vector_ref(profile_id, version_id, chunk_id, checksum: str) -> str:
    return f"embedding://profiles/{profile_id}/versions/{version_id}/chunks/{chunk_id}#{checksum}"


def _bind_chunk_vectors(model: AIModel, profile: EmbeddingProfile, version_id, chunks: list[Chunk], vectors: list[list[float]],
                        texts: list[str], *, counter=None, estimate_missing: bool = True) -> None:
    """Point each chunk at its vector: content hash, model, vector reference and token count.

    Without an exact ``counter`` the token count is estimated, or left as it is when ``estimate_missing`` is False.
    The checksum is the SHA-256 of the compact JSON vector (numbers only, so ASCII escaping does not change it).
    """
    for chunk, vector, text in zip(chunks, vectors, texts, strict=True):
        strategy = chunk.chunk_strategy if isinstance(chunk.chunk_strategy, dict) else {}
        checksum = hashlib.sha256(json.dumps(vector, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
        chunk.embedding_content_hash = embedding_content_hash(retrieval_text=text, embedding_model=str(model.id),
            embedding_model_version=model_name(model), embedding_dimension=profile.vector_dimension,
            normalizer_version=str(strategy["normalizer_version"]), tokenizer_version=str(strategy["tokenizer_version"]))
        chunk.embedding_model_id = model.id
        chunk.embedding_vector_ref = embedding_vector_ref(profile.id, version_id, chunk.id, checksum)
        if counter:
            chunk.token_count = counter.count(text)
        elif estimate_missing:
            chunk.token_count = estimated_tokens(text)


def embedding_reuse_key(model: AIModel, chunk: Chunk, retrieval: str, profile: EmbeddingProfile | None) -> str:
    strategy = chunk.chunk_strategy or {}
    return hashlib.sha256(json.dumps({"model_id":str(model.id), "config_version":model.config_version,
        "model_name":model_name(model), "profile":str(profile.id) if profile else None,
        "dimension":profile.vector_dimension if profile else None, "retrieval":retrieval,
        "normalizer":strategy.get("normalizer_version"), "tokenizer":strategy.get("tokenizer_version")},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_canonical_embeddings(session: Session, *, project: Project, version: DocumentVersion, chunks: list[Chunk]) -> EmbeddingBatch:
    if not chunks:
        raise AppError("embedding_chunks_required", "No chunks are available for embedding", status_code=409)
    model = _active_embedding_model(session, project, version)
    profile = session.get(EmbeddingProfile, version.embedding_profile_id) if version.embedding_profile_id else None
    texts = [resolve_embedding_retrieval_text(chunk, model=model, profile=profile) for chunk in chunks]
    content_fingerprint = _content_fingerprint(model, chunks, texts)
    build = _completed_build(session, version, content_fingerprint)
    if build is None:
        raise AppError("canonical_embedding_build_required", "A completed canonical embedding build is required before indexing", status_code=409)
    return _load_embedding_batch(session, model, version, chunks, build, texts=texts)


def load_published_embeddings(
    session: Session, *, project: Project, version: DocumentVersion,
    chunks: list[Chunk], build: EmbeddingBuild,
) -> EmbeddingBatch:
    """Read only the selected published build; never select a newer staged build.

    A switch must not bind a model/profile or upgrade provisional retrieval hashes
    as a side effect of checking readiness. The caller holds the governance fence.
    """
    if (build.status != "published" or build.project_id != project.id
            or build.document_id != version.document_id or build.document_version_id != version.id
            or version.project_id != project.id or build.embedding_profile_id != version.embedding_profile_id
            or not chunks or any(chunk.status != "active" or chunk.project_id != project.id
                or chunk.document_id != version.document_id or chunk.document_version_id != version.id for chunk in chunks)):
        raise AppError("canonical_embedding_build_invalid", "Published build scope is invalid", status_code=409)
    profile = session.get(EmbeddingProfile, build.embedding_profile_id)
    if profile is None:
        raise AppError("canonical_embedding_build_invalid", "Published build profile is invalid", status_code=409)
    texts = [resolve_index_retrieval_text(chunk, profile=profile) for chunk in chunks]
    model = session.get(AIModel, build.model_id) if build.model_id else None
    if (profile is None or model is None or profile.model_id != model.id
            or version.embedding_model_id != model.id or profile.model_version != model_name(model)
            or build.vector_dimension != profile.vector_dimension or profile.vector_dimension <= 0):
        raise AppError("canonical_embedding_build_invalid", "Published build profile is invalid", status_code=409)
    return _load_embedding_batch(session, model, version, chunks, build, texts=texts, bind_version=False)


def load_staging_embeddings(session: Session, *, project: Project, version: DocumentVersion, chunks: list[Chunk]) -> EmbeddingBatch:
    """Verify existing content/profile/vectors without rebinding or embedding.

    Approval lock increments are not content revisions. Fingerprints and vector
    identity, rather than governance status or newest-created build, are evidence.
    """
    model = _active_embedding_model(session, project, version)
    profile = session.get(EmbeddingProfile, version.embedding_profile_id) if version.embedding_profile_id else None
    if (version.project_id != project.id or profile is None or profile.model_id != model.id
            or profile.model_version != model_name(model) or profile.vector_dimension <= 0
            or not chunks or any(chunk.status != "active" or chunk.project_id != project.id
                or chunk.document_id != version.document_id or chunk.document_version_id != version.id for chunk in chunks)):
        raise AppError("canonical_embedding_build_invalid", "Staging embedding scope or profile is invalid", status_code=409)
    texts = [resolve_index_retrieval_text(chunk, profile=profile) for chunk in chunks]
    fingerprint = _content_fingerprint(model, chunks, texts)
    build = session.scalar(select(EmbeddingBuild).where(
        EmbeddingBuild.project_id == project.id, EmbeddingBuild.document_id == version.document_id,
        EmbeddingBuild.document_version_id == version.id, EmbeddingBuild.embedding_profile_id == profile.id,
        EmbeddingBuild.content_fingerprint == fingerprint, EmbeddingBuild.status.in_(("completed", "staged")),
    ).order_by(desc(EmbeddingBuild.build_revision), desc(EmbeddingBuild.created_at), EmbeddingBuild.id).limit(1))
    if build is None:
        raise AppError("canonical_embedding_build_required", "A matching existing staging build is required", status_code=409)
    return _load_embedding_batch(session, model, version, chunks, build, texts=texts, bind_version=False)


def embed_query(
    session: Session,
    *,
    profile: EmbeddingProfile,
    question: str,
    settings: Settings | None = None,
    project_id: UUID | None = None,
    actor_user_id: UUID | None = None,
    source_channel: str = "chat_test",
    correlation_id: str | None = None,
) -> tuple[AIModel, list[float]]:
    model, vectors = embed_queries(session, profile=profile, questions=[question], settings=settings, project_id=project_id,
                                   actor_user_id=actor_user_id, source_channel=source_channel, correlation_id=correlation_id)
    return model, vectors[0]


def embed_queries(
    session: Session,
    *,
    profile: EmbeddingProfile,
    questions: list[str],
    settings: Settings | None = None,
    project_id: UUID | None = None,
    actor_user_id: UUID | None = None,
    source_channel: str = "chat_test",
    correlation_id: str | None = None,
) -> tuple[AIModel, list[list[float]]]:
    """Query vectors for one or more questions in one provider request, recorded as one usage row
    (CHG-578 PARALLEL578-001: sub-questions share a request; `vector_count` is the number of questions)."""
    model = session.get(AIModel, profile.model_id)
    if model is None or not model.is_active or model.deleted_at is not None:
        raise AppError("embedding_provider_required", "An active Embedding Provider is required for hybrid retrieval", status_code=409)
    texts = [question.strip() for question in questions]
    if not texts or not all(texts):
        raise AppError("query_text_required", "Question text is required for retrieval", status_code=422)
    started = perf_counter()
    event_id = uuid4()
    created_at = datetime.now(UTC)
    response: dict[str, Any] | None = None
    vectors: list[list[float]] | None = None
    try:
        response = _post_openai_embeddings(model, settings or get_settings(), texts)
        if not isinstance(response, dict):
            raise AppError("embedding_response_invalid", "Embedding adapter response is invalid", status_code=502)
        vectors = _openai_embedding_vectors(response)
        if len(vectors) != len(texts):
            raise AppError("query_embedding_failed", "Embedding Provider returned an invalid query vector", status_code=502)
        if any(len(vector) != profile.vector_dimension for vector in vectors):
            raise AppError("embedding_profile_mismatch", "Query embedding dimension does not match the retrieval profile", status_code=409)
    except AppError as exc:
        not_dispatched = exc.code == "embedding_adapter_credential_required" or exc.code in MODEL_CREDENTIAL_ERRORS
        record_query_embedding_usage(
            model=model, event_id=event_id,
            source_channel=source_channel, status="failed",
            token_usage=response.get("usage") if isinstance(response, dict) and isinstance(response.get("usage"), dict) else None,
            error_code=exc.code, attempted=not not_dispatched,
            latency_ms=max(0, int((perf_counter() - started) * 1000)),
            project_id=project_id, actor_user_id=actor_user_id,
            correlation_id=correlation_id, vector_count=len(vectors) if vectors is not None else None,
            created_at=created_at,
        )
        raise
    usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
    record_query_embedding_usage(
        model=model, event_id=event_id, source_channel=source_channel,
        status="success", token_usage=usage,
        latency_ms=max(0, int((perf_counter() - started) * 1000)),
        project_id=project_id, actor_user_id=actor_user_id,
        correlation_id=correlation_id, vector_count=len(vectors), created_at=created_at,
    )
    return model, vectors


def model_name(model: AIModel) -> str:
    value = _string((model.config or {}).get("model_name") or model.name)
    if not value:
        raise AppError("embedding_model_name_required", "Embedding Model model_name is required", status_code=422)
    return value


def estimated_tokens(text: str) -> int:
    return max(1, UnicodeTokenCounter().count(text))


def _validate_integrity_inputs(model, version, chunks, texts, settings):
    from app.domain.embedding_capacity import resolve_input_contract, chunking_error
    snapshots = [(chunk.chunk_strategy or {}).get("embedding_input_contract") for chunk in chunks]
    if not any(snapshots) and (version.chunk_strategy or {}).get("chunker_version") != "structure-chunker-v3":
        return None  # Historical v2 retains its existing read/build contract.
    saved = (version.chunk_strategy or {}).get("embedding_input_contract") or next((value for value in snapshots if value), None)
    if not saved:
        raise chunking_error("chunk_model_capacity_unavailable")
    contract = resolve_input_contract(model, settings, saved=saved)
    for chunk, text, snapshot in zip(chunks, texts, snapshots, strict=True):
        if snapshot != saved or (chunk.chunk_strategy or {}).get("tokenizer_version") != contract.counter.version:
            raise chunking_error("chunk_model_capacity_unavailable")
        count = contract.counter.count(text)
        if count > contract.limit:
            raise chunking_error("chunk_atomic_unit_too_large", contract=contract, input_tokens=count)
    return contract.counter


def _content_fingerprint(model: AIModel, chunks: list[Chunk], texts: list[str]) -> str:
    config = model.config if isinstance(model.config, dict) else {}
    structure_aware = any((chunk.chunk_strategy or {}).get("structure_aware") or (chunk.chunk_strategy or {}).get("source") == "structure_aware" for chunk in chunks)
    configured_mapping_version = _int(config.get("mapping_version"), default=2 if structure_aware else 1)
    mapping_version = max(2, configured_mapping_version) if structure_aware else configured_mapping_version
    payload = {
        "model_id": str(model.id),
        "config_version": model.config_version,
        "model_name": model_name(model),
        "requested_dimension": _int(config.get("dimensions") or config.get("embedding_dimension"), default=0),
        "mapping_version": mapping_version,
        "chunks": [_fingerprint_chunk(chunk, text) for chunk, text in zip(chunks, texts, strict=True)],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _fingerprint_chunk(chunk: Chunk, text: str) -> dict[str, object]:
    strategy = chunk.chunk_strategy if isinstance(chunk.chunk_strategy, dict) else {}
    normalizer_version = str(strategy["normalizer_version"])
    tokenizer_version = str(strategy["tokenizer_version"])
    return {
        "id": str(chunk.id),
        "index": chunk.chunk_index,
        "stable_chunk_key": chunk.stable_chunk_key,
        "preprocessing_hash": provisional_retrieval_hash(
            retrieval_text=text,
            normalizer_version=normalizer_version,
            tokenizer_version=tokenizer_version,
        ),
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "normalizer_version": normalizer_version,
        "tokenizer_version": tokenizer_version,
    }


def _completed_build(session: Session, version: DocumentVersion, content_fingerprint: str) -> EmbeddingBuild | None:
    return session.scalar(select(EmbeddingBuild).where(
        EmbeddingBuild.document_version_id == version.id,
        EmbeddingBuild.content_fingerprint == content_fingerprint,
        EmbeddingBuild.status.in_(("completed", "staged", "published")),
    ).order_by(desc(EmbeddingBuild.build_revision)).limit(1))


def _persist_embedding_build(
    session: Session,
    model: AIModel,
    profile: EmbeddingProfile,
    version: DocumentVersion,
    chunks: list[Chunk],
    texts: list[str],
    vectors: list[list[float]],
    content_fingerprint: str,
    usage: dict[str, Any],
) -> EmbeddingBuild:
    latest_revision = session.scalar(select(EmbeddingBuild.build_revision).where(EmbeddingBuild.document_version_id == version.id, EmbeddingBuild.embedding_profile_id == profile.id).order_by(desc(EmbeddingBuild.build_revision)).limit(1)) or 0
    now = datetime.now(UTC)
    token_count = sum(chunk.token_count or estimated_tokens(text) for chunk, text in zip(chunks, texts, strict=True))
    vector_checksums = [hashlib.sha256(json.dumps(vector, separators=(",", ":")).encode("utf-8")).hexdigest() for vector in vectors]
    build = EmbeddingBuild(
        id=uuid4(),
        project_id=version.project_id,
        document_id=version.document_id,
        document_version_id=version.id,
        embedding_profile_id=profile.id,
        build_revision=latest_revision + 1,
        status="completed",
        chunk_count=len(chunks),
        checksum=hashlib.sha256("".join(vector_checksums).encode("ascii")).hexdigest(),
        content_fingerprint=content_fingerprint,
        model_id=model.id,
        vector_dimension=profile.vector_dimension,
        token_count=token_count,
        usage=usage,
        completed_at=now,
        created_at=now,
        updated_at=now,
    )
    session.add(build)
    session.flush()
    for chunk, text, vector, checksum in zip(chunks, texts, vectors, vector_checksums, strict=True):
        session.add(EmbeddingBuildVector(
            id=uuid4(),
            embedding_build_id=build.id,
            chunk_id=chunk.id,
            chunk_index=chunk.chunk_index,
            vector=vector,
            vector_checksum=checksum,
            token_count=chunk.token_count or estimated_tokens(text),
            created_at=now,
        ))
    return build


def _load_embedding_batch(session: Session, model: AIModel, version: DocumentVersion, chunks: list[Chunk], build: EmbeddingBuild, *, texts: list[str] | None = None, bind_version: bool = True) -> EmbeddingBatch:
    profile = session.get(EmbeddingProfile, build.embedding_profile_id)
    if profile is None or build.model_id != model.id or build.vector_dimension != profile.vector_dimension:
        raise AppError("canonical_embedding_build_invalid", "Canonical embedding build metadata is invalid", status_code=409)
    resolved_texts = texts or [resolve_embedding_retrieval_text(chunk, model=model, profile=profile) for chunk in chunks]
    expected_fingerprint = _content_fingerprint(model, chunks, resolved_texts)
    if build.content_fingerprint != expected_fingerprint:
        raise AppError("canonical_embedding_build_invalid", "Canonical embedding build fingerprint is invalid", status_code=409)
    rows = list(session.scalars(select(EmbeddingBuildVector).where(EmbeddingBuildVector.embedding_build_id == build.id).order_by(EmbeddingBuildVector.chunk_index)))
    ordered_chunks = sorted(chunks, key=lambda chunk: chunk.chunk_index)
    if len(rows) != len(ordered_chunks) or build.chunk_count != len(ordered_chunks):
        raise AppError("canonical_embedding_build_invalid", "Canonical embedding vector count is invalid", status_code=409)
    vectors: list[list[float]] = []
    for row, chunk in zip(rows, ordered_chunks, strict=True):
        if (row.chunk_id != chunk.id or row.chunk_index != chunk.chunk_index
                or not isinstance(row.vector, list) or len(row.vector) != profile.vector_dimension
                or any(isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) for value in row.vector)):
            raise AppError("canonical_embedding_build_invalid", "Canonical embedding vector mapping is invalid", status_code=409)
        if not stored_vector_matches(row.vector, row.vector_checksum):
            raise AppError("canonical_embedding_build_invalid", "Canonical embedding vector checksum is invalid", status_code=409)
        vectors.append([float(value) for value in row.vector])
    if bind_version:
        version.embedding_model_id = model.id
        version.embedding_profile_id = profile.id
    return EmbeddingBatch(model=model, profile=profile, vectors=vectors, usage=build.usage or {}, build=build, adapter_source="canonical-embedding-build")


def _active_embedding_model(session: Session, project: Project, version: DocumentVersion) -> AIModel:
    model_id = version.embedding_model_id or project.embedding_model_id
    model = session.get(AIModel, model_id) if model_id is not None else None
    if model is None or not model.is_active or model.deleted_at is not None:
        raise AppError("embedding_model_required", "An active Embedding Model is required", status_code=409)
    provider = model.provider.strip().lower()
    if provider not in {"openai", "vllm", "custom"}:
        raise AppError("embedding_provider_unsupported", "Embedding Model provider is not supported", status_code=422, details={"provider": model.provider})
    return model


def _profile_for_vectors(session: Session, model: AIModel, version: DocumentVersion, vectors: list[list[float]], *, chunks: list[Chunk] | None = None) -> EmbeddingProfile:
    dimension = len(vectors[0]) if vectors else 0
    if dimension <= 0 or any(len(vector) != dimension for vector in vectors):
        raise AppError("embedding_dimension_invalid", "Embedding adapter returned invalid vector dimensions", status_code=502)
    config = model.config if isinstance(model.config, dict) else {}
    model_version = model_name(model)
    distance_method = _string(config.get("distance_method") or "cosine") or "cosine"
    structure_aware = bool((version.chunk_strategy or {}).get("structure_aware")) or any(
        bool((chunk.chunk_strategy or {}).get("structure_aware")) for chunk in (chunks or [])
    )
    configured_mapping_version = _int(config.get("mapping_version"), default=2 if structure_aware else 1)
    mapping_version = max(2, configured_mapping_version) if structure_aware else configured_mapping_version
    return ensure_embedding_profile(session, model_id=model.id, model_version=model_version, vector_dimension=dimension,
                                    distance_method=distance_method, mapping_version=mapping_version,
                                    chunk_strategy={})  # CHG-598 EMBPROF598-001


def ensure_embedding_profile(session: Session, *, model_id, model_version: str, vector_dimension: int, distance_method: str,
                             mapping_version: int, chunk_strategy: dict) -> EmbeddingProfile:
    """Return the one profile for these settings, creating it if needed (CHG-597 EMBPROF597-001).

    Two documents can reach their first embedding step for a new model at the same moment. A plain select-then-insert
    let both insert and the unique constraint failed one document. The insert now skips an existing row (it waits for a
    concurrent insert to commit), and the row is then read."""
    key = (EmbeddingProfile.model_id == model_id, EmbeddingProfile.model_version == model_version,
           EmbeddingProfile.vector_dimension == vector_dimension, EmbeddingProfile.distance_method == distance_method,
           EmbeddingProfile.mapping_version == mapping_version)
    profile = session.scalar(select(EmbeddingProfile).where(*key))
    if profile is not None:
        return profile
    now = datetime.now(UTC)
    session.flush()
    session.execute(pg_insert(EmbeddingProfile).values(
        id=uuid4(), model_id=model_id, model_version=model_version, vector_dimension=vector_dimension,
        distance_method=distance_method, chunk_strategy=chunk_strategy, mapping_version=mapping_version,
        created_at=now, updated_at=now,
    ).on_conflict_do_nothing(index_elements=["model_id", "model_version", "vector_dimension", "distance_method", "mapping_version"]))
    return session.scalars(select(EmbeddingProfile).where(*key).execution_options(populate_existing=True)).one()


def _post_openai_embeddings(model: AIModel, settings: Settings, texts: list[str], *, before_dispatch=None) -> dict[str, Any]:
    config = model.config if isinstance(model.config, dict) else {}
    body: dict[str, Any] = {"model": model_name(model), "input": texts}
    dimensions = _int(config.get("dimensions") or config.get("embedding_dimension"), default=0)
    if dimensions > 0:
        body["dimensions"] = dimensions
    url = openai_embeddings_url(_string(config.get("base_url") or model.endpoint or settings.provider_openai_base_url))
    headers = _embedding_auth_headers(model, settings)
    verify_tls = _verify_tls(config)
    if before_dispatch is not None:
        provider_client(verify_tls)
        before_dispatch()
    try:
        return post_provider_json(url, body, headers=headers, timeout_seconds=_timeout(config, default=60), verify_tls=verify_tls)
    except ProviderRejectedError as exc:
        raise AppError("embedding_adapter_provider_rejected", "Embedding adapter provider rejected the request", status_code=502, details={"status_code": exc.status_code}) from exc
    except ProviderUnavailableError as exc:
        raise AppError("embedding_adapter_unavailable", "Embedding adapter endpoint is unavailable", status_code=503) from exc


# EMB517-001 (B-094): providers cap one request (TEI 32 inputs by default, Cohere 96, Gemini 100,
# OpenAI 2,048 inputs and 300,000 tokens), so a build is sent in requests no larger than these.
EMBEDDING_REQUEST_MAX_INPUTS = 32
EMBEDDING_REQUEST_MAX_TOKENS = 100_000


@dataclass
class EmbeddingRequest:
    """One provider request of a build: its input slice, usage, latency and, when it failed, the error code."""
    start: int
    end: int
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    error_code: str | None = None
    attempts: int = 1  # CHG-529 RLRETRY529-005: requests sent, retries included

    @property
    def size(self) -> int:
        return self.end - self.start


def embedding_request_slices(texts: list[str], counter: Any = None) -> list[tuple[int, int]]:
    """Split build inputs, in order, into requests of at most 32 inputs and about 100,000 tokens.
    An input larger than the token budget goes alone."""
    slices: list[tuple[int, int]] = []
    start, tokens = 0, 0
    for index, text in enumerate(texts):
        cost = counter.count(text) if counter else estimated_tokens(text)
        if index > start and (index - start >= EMBEDDING_REQUEST_MAX_INPUTS or tokens + cost > EMBEDDING_REQUEST_MAX_TOKENS):
            slices.append((start, index))
            start, tokens = index, 0
        tokens += cost
    if texts:
        slices.append((start, len(texts)))
    return slices


def request_embeddings(model: AIModel, settings: Settings, texts: list[str], *, requests: list[EmbeddingRequest],
                       slices: list[tuple[int, int]] | None = None, counter: Any = None,
                       before_dispatch=None) -> tuple[list[list[float]], dict[str, Any]]:
    """Embed `texts` in provider-sized requests, one after another, keeping input order (EMB517-001).

    Every request sent is appended to `requests`; the request that fails keeps its error code and the
    error is raised, so the caller records one usage event per request (EMB517-002). Returns the
    vectors and the usage of all requests."""
    vectors: list[list[float]] = []
    policy = retry_policy_for(model, settings, "embedding_build")  # CHG-529 RLRETRY529-004: builds retry, queries do not
    for index, (start, end) in enumerate(slices if slices is not None else embedding_request_slices(texts, counter)):
        request = EmbeddingRequest(start, end)
        requests.append(request)
        started = perf_counter()
        response: Any = None
        sent = None
        try:
            with provider_retry(policy) as sent:
                response = _post_openai_embeddings(model, settings, texts[start:end],
                                                   before_dispatch=before_dispatch if index == 0 else None)
            values = _openai_embedding_vectors(response)
            if len(values) != end - start:
                raise AppError("embedding_result_count_mismatch", "Embedding vector count does not match inputs", status_code=502)
            if any(not math.isfinite(value) for vector in values for value in vector):
                raise AppError("embedding_response_invalid", "Embedding vectors contain invalid values", status_code=502)
        except Exception as exc:
            request.error_code = error_code(exc, "embedding_request_failed")
            raise
        finally:
            request.latency_ms = max(0, int((perf_counter() - started) * 1000))
            request.attempts = max(1, sent.attempts if sent else 1)
            if isinstance(response, dict) and isinstance(response.get("usage"), dict):
                request.usage = dict(response["usage"])
        vectors.extend(values)
    return vectors, _summed_usage(requests)


def _summed_usage(requests: list[EmbeddingRequest]) -> dict[str, Any]:
    if len(requests) == 1:
        return dict(requests[0].usage)
    total: dict[str, Any] = {}
    for request in requests:
        for key, value in request.usage.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total[key] = total.get(key, 0) + value
    return total


def embedding_request_event_id(attempt_event_id: UUID, index: int) -> UUID:
    """Usage event id of request `index` in a durable build; the first request keeps the attempt id."""
    return attempt_event_id if index == 0 else uuid5(attempt_event_id, f"embedding-request-{index}")


def record_build_requests(session: Session, model: AIModel, requests: list[EmbeddingRequest], *, usage_purpose: str,
                          source_channel: str, project_id: UUID, document_id: UUID, version_id: UUID,
                          metadata: dict[str, Any] | None = None, base_usage: dict[str, Any] | None = None,
                          independent: bool = False) -> None:
    """One usage event per provider request (EMB517-002). A build sent in one request records as before;
    several requests add request_index and request_count to the event metadata.

    CHG-520 USE520-001: ``independent`` commits each event in its own transaction (the caller's session is not
    touched), for callers whose own work may still roll back after the provider has answered."""
    from app.domain.model_usage import commit_model_usage
    count = len(requests)
    for index, request in enumerate(requests):
        failed = request.error_code is not None
        details = {} if count == 1 else {"request_index": index, "request_count": count}
        values = dict(model=model, usage_purpose=usage_purpose, source_channel=source_channel,
                      status="failed" if failed else "success", error_code=request.error_code,
                      token_usage=None if failed else {**(base_usage or {}), **request.usage},
                      latency_ms=request.latency_ms, attempt_number=request.attempts, project_id=project_id, document_id=document_id,
                      document_version_id=version_id, chunk_count=request.size,
                      vector_count=None if failed else request.size, metadata={**(metadata or {}), **details} or None)
        if independent:
            commit_model_usage(**values)
        else:
            record_model_usage(session, **values)


def openai_embeddings_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    lowered = normalized.lower()
    if lowered.endswith("/embeddings"):
        return normalized
    if lowered.endswith("/responses"):
        normalized = normalized[: -len("/responses")]
    if lowered.endswith("/chat/completions"):
        normalized = normalized[: -len("/chat/completions")]
    return f"{normalized}/embeddings"


def _embedding_auth_headers(model: AIModel, settings: Settings) -> dict[str, str]:
    api_key = _resolve_model_api_key(model, settings)
    if not api_key:
        raise AppError("embedding_adapter_credential_required", "Embedding adapter API key is required", status_code=409)
    return {"Authorization": f"Bearer {api_key}"}


def _resolve_model_api_key(model: AIModel, settings: Settings) -> str | None:
    return resolve_model_credential(settings, model)


def _openai_embedding_vectors(payload: dict[str, Any]) -> list[list[float]]:
    data = payload.get("data")
    if not isinstance(data, list):
        raise AppError("embedding_response_invalid", "Embedding adapter response did not contain data", status_code=502)
    ordered = sorted(data, key=lambda item: int(item.get("index", 0)) if isinstance(item, dict) else 0)
    vectors: list[list[float]] = []
    for item in ordered:
        if not isinstance(item, dict) or not isinstance(item.get("embedding"), list):
            raise AppError("embedding_response_invalid", "Embedding adapter response did not contain vectors", status_code=502)
        try:
            vectors.append(normalize_vector([float(value) for value in item["embedding"]]))
        except (TypeError, ValueError) as exc:
            raise AppError("embedding_response_invalid", "Embedding adapter vector contains invalid values", status_code=502) from exc
    return vectors


def resolve_embedding_retrieval_text(
    chunk: Chunk,
    *,
    model: AIModel | None = None,
    profile: EmbeddingProfile | None = None,
) -> str:
    """Resolve the sole valid input for a new or rebuilt embedding.

    This deliberately rejects legacy display/raw fallbacks.  Legacy rows remain
    readable through :func:`legacy_read_only_chunk_text`, but must be reprocessed
    before any Provider, vector-build, or index-write path can use them.
    """

    text = (chunk.retrieval_text or "").strip()
    strategy = chunk.chunk_strategy if isinstance(chunk.chunk_strategy, dict) else {}
    required_versions = ("parser_version", "chunker_version", "normalizer_version", "tokenizer_version")
    missing = [name for name in required_versions if not str(strategy.get(name) or "").strip()]
    content_hash = str(chunk.embedding_content_hash or "").strip().lower()
    if not text or missing or len(content_hash) != 64 or any(character not in "0123456789abcdef" for character in content_hash):
        _raise_reprocessing_required(chunk, missing=missing, reason="retrieval_evidence_missing")

    normalizer_version = str(strategy["normalizer_version"])
    tokenizer_version = str(strategy["tokenizer_version"])
    allowed_hashes = {
        provisional_retrieval_hash(
            retrieval_text=text,
            normalizer_version=normalizer_version,
            tokenizer_version=tokenizer_version,
        )
    }
    if model is not None and profile is not None:
        allowed_hashes.add(
            embedding_content_hash(
                retrieval_text=text,
                embedding_model=str(model.id),
                embedding_model_version=model_name(model),
                embedding_dimension=profile.vector_dimension,
                normalizer_version=normalizer_version,
                tokenizer_version=tokenizer_version,
            )
        )
    if content_hash not in allowed_hashes:
        _raise_reprocessing_required(chunk, missing=[], reason="retrieval_hash_mismatch")
    return text


def resolve_index_retrieval_text(chunk: Chunk, *, profile: EmbeddingProfile) -> str:
    """Validate the final model/dimension-bound retrieval evidence for indexing."""

    if chunk.embedding_model_id != profile.model_id:
        _raise_reprocessing_required(chunk, missing=[], reason="embedding_model_mismatch")
    text = (chunk.retrieval_text or "").strip()
    strategy = chunk.chunk_strategy if isinstance(chunk.chunk_strategy, dict) else {}
    missing = [name for name in ("parser_version", "chunker_version", "normalizer_version", "tokenizer_version") if not str(strategy.get(name) or "").strip()]
    if not text or missing:
        _raise_reprocessing_required(chunk, missing=missing, reason="retrieval_evidence_missing")
    expected = embedding_content_hash(
        retrieval_text=text,
        embedding_model=str(profile.model_id),
        embedding_model_version=profile.model_version,
        embedding_dimension=profile.vector_dimension,
        normalizer_version=str(strategy["normalizer_version"]),
        tokenizer_version=str(strategy["tokenizer_version"]),
    )
    if chunk.embedding_content_hash != expected:
        _raise_reprocessing_required(chunk, missing=[], reason="retrieval_hash_mismatch")
    return text


def legacy_read_only_chunk_text(chunk: Chunk) -> str:
    """Compatibility projection for already-active legacy reads only.

    Embedding and index writers must never call this resolver.
    """

    return (chunk.retrieval_text or chunk.content or chunk.markdown_content or "").strip()


def _raise_reprocessing_required(chunk: Chunk, *, missing: list[str], reason: str) -> None:
    raise AppError(
        "retrieval_reprocessing_required",
        "Chunk retrieval representations must be reprocessed before embedding or indexing",
        status_code=409,
        details={"chunk_id": str(chunk.id), "reason": reason, "missing_evidence": missing},
    )


def _timeout(config: dict[str, object], *, default: int = 60) -> int:
    return max(1, min(_int(config.get("timeout_seconds") or config.get("timeout"), default=default), 300))


def _verify_tls(config: dict[str, object]) -> bool:
    return verify_tls_setting(config)


def _string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value: object, *, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default
