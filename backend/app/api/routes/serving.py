from __future__ import annotations

import hashlib
import json
from collections import deque
from datetime import UTC, datetime
from time import perf_counter
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.domain.project_access import get_scoped_project as _get_scoped_project
from app.domain.chat_conversations import conversation_identities, lock_conversation, require_conversation_identity, validate_visible_identity
from app.api.schemas import (
    NotificationCountResponse,
    NotificationPage,
    NotificationResponse,
    ProjectChatConversationDeleteResponse,
    ProjectChatConversationPage,
    ProjectChatCitation,
    ProjectChatConversationResponse,
    ProjectChatFeedbackPayload,
    ProjectChatQueryPayload,
    ProjectChatQueryResponse,
    ProjectChatRecordResponse,
    ProjectGraphEdge,
    ProjectGraphNode,
    ProjectGraphResponse,
    ProjectServingDocumentStatus,
    ProjectServingStatusResponse,
    ValidationRunCreatePayload,
    ValidationCancellationResponse,
    ValidationRunItemResponse,
    ValidationRunItemPage,
    ValidationRunPage,
    ValidationRunResponse,
)
from app.core.csv_export import csv_row
from app.core.cursor import cursor_filter_hash, decode_cursor, encode_cursor
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import AIModel, ActiveVersionManifest, ChatFeedbackEvent, ChatRecord, Chunk, Document, DocumentVersion, EmbeddingBuild, GraphSyncJob, Notification, OutboxEvent, Project, ProjectOwner, ValidationRun, ValidationRunItem
from app.db.session import get_db
from app.domain.validation_runner import _uuid_set
from app.domain.project_retrieval import (
    _active_retrieval_manifest_query,
    _generate_citation_bound_answer,
    _resolve_document_staging_scope,
    _resolve_retrieval_scope,
    _search_document_staging_chunks,
    _search_published_chunks,
    _select_chat_model,
)
from app.domain.chat_citations import citation_persistence_payload, compact_citation_view, hydrate_citation_groups, validate_citation_markers
from app.domain.model_usage import record_model_usage
from app.domain.retrieval_tuning import resolve_retrieval_tuning
from app.domain.conversation_history import chat_test_context
from app.domain.validation_scenarios import normalized_key, scenario_summary, validate_scenarios
from app.domain.chunk_artifacts import chunk_artifact_state
from app.domain.system_prompts import resolve_system_prompt
from app.security.context import IdentityContext, get_identity_context
from app.services.audit import add_audit
from app.db.models import User
from app.security.project_roles import require_project_operation


router = APIRouter(tags=["serving"])


@router.get("/projects/{project_id}/graph", response_model=ProjectGraphResponse)
def get_project_graph(project_id: UUID, node_limit: int = Query(default=120, ge=10, le=500), context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ProjectGraphResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "view_graph", code="project_graph_view_required")  # CHG-514
    active_ids = _active_version_ids(session, project.id)
    if not active_ids:
        return ProjectGraphResponse(project_id=project.id, nodes=[], edges=[], node_limit=node_limit,
                                    total_node_count=0, total_edge_count=0)

    graph = _project_graph_without_chunk_content(session, project, active_ids, node_limit)
    graph.updated_at = session.scalar(  # CHG-495 UIRD-API-005: the last completed graph synchronization
        select(func.max(GraphSyncJob.completed_at)).where(GraphSyncJob.project_id == project.id,
            GraphSyncJob.document_version_id.in_(active_ids), GraphSyncJob.status == "completed"))
    return _hydrate_graph_chunk_content(session, graph, project.id, active_ids)


@router.get("/projects/{project_id}/graph/neighbors", response_model=ProjectGraphResponse)
def get_project_graph_neighbors(project_id: UUID, node_id: str, node_limit: int = Query(default=80, ge=10, le=200), context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ProjectGraphResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "view_graph", code="project_graph_view_required")  # CHG-514
    active_ids = _active_version_ids(session, project.id)
    if not active_ids:
        return ProjectGraphResponse(project_id=project.id, nodes=[], edges=[], node_limit=node_limit)
    graph = _project_graph_without_chunk_content(session, project, active_ids, min(500, max(node_limit * 4, node_limit)))
    neighbor_graph = _neighbor_graph(graph, node_id, node_limit)
    return _hydrate_graph_chunk_content(session, neighbor_graph, project.id, active_ids)


@router.get("/projects/{project_id}/graph/paths", response_model=ProjectGraphResponse)
def get_project_graph_paths(project_id: UUID, source_id: str, target_id: str, max_depth: int = Query(default=4, ge=1, le=8), node_limit: int = Query(default=120, ge=10, le=500), context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ProjectGraphResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "view_graph", code="project_graph_view_required")  # CHG-514
    active_ids = _active_version_ids(session, project.id)
    if not active_ids:
        return ProjectGraphResponse(project_id=project.id, nodes=[], edges=[], node_limit=node_limit)
    graph = _project_graph_without_chunk_content(session, project, active_ids, node_limit)
    node_ids = {node.id for node in graph.nodes}
    if source_id not in node_ids or target_id not in node_ids:
        raise AppError("graph_node_not_found", "Graph node was not found in the authorized Project scope", status_code=404)
    adjacency: dict[str, list[tuple[str, str]]] = {}
    for edge in graph.edges:
        adjacency.setdefault(edge.source, []).append((edge.target, edge.id))
        adjacency.setdefault(edge.target, []).append((edge.source, edge.id))
    queue = deque([(source_id, [source_id], [])])
    visited = {source_id}
    found_nodes: list[str] | None = None
    found_edges: list[str] | None = None
    while queue:
        current, path_nodes, path_edges = queue.popleft()
        if current == target_id:
            found_nodes, found_edges = path_nodes, path_edges
            break
        if len(path_edges) >= max_depth:
            continue
        for neighbor, edge_id in adjacency.get(current, []):
            if neighbor in visited:
                continue
            visited.add(neighbor)
            queue.append((neighbor, [*path_nodes, neighbor], [*path_edges, edge_id]))
    if found_nodes is None or found_edges is None:
        return ProjectGraphResponse(project_id=project_id, nodes=[], edges=[], truncated=graph.truncated, node_limit=node_limit)
    node_set, edge_set = set(found_nodes), set(found_edges)
    path_graph = ProjectGraphResponse(
        project_id=project_id,
        truncated=graph.truncated,
        nodes=[node for node in graph.nodes if node.id in node_set],
        edges=[edge for edge in graph.edges if edge.id in edge_set],
        node_limit=node_limit,
    )
    return _hydrate_graph_chunk_content(session, path_graph, project.id, active_ids)


@router.get(
    "/projects/{project_id}/documents/{document_id}/versions/{version_id}/graph",
    response_model=ProjectGraphResponse,
)
def get_document_version_graph(
    project_id: UUID,
    document_id: UUID,
    version_id: UUID,
    node_limit: int = Query(default=120, ge=10, le=500),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectGraphResponse:
    project = _get_scoped_project(session, project_id, context)
    document = session.get(Document, document_id)
    version = session.get(DocumentVersion, version_id)
    if (
        document is None
        or document.project_id != project.id
        or document.is_deleted
        or version is None
        or version.project_id != project.id
        or version.document_id != document.id
    ):
        raise AppError("document_version_not_found", "Document version was not found in the authorized scope", status_code=404)
    version_ids = {version.id}
    graph = _project_graph_without_chunk_content(session, project, version_ids, node_limit, allow_preview=True)
    return _hydrate_graph_chunk_content(session, graph, project.id, version_ids)


@router.get("/projects/{project_id}/serving-status", response_model=ProjectServingStatusResponse, response_model_exclude_unset=True)
def get_project_serving_status(
    project_id: UUID,
    request: Request,
    cursor: str | None = Query(default=None, max_length=1024),
    limit: int | None = Query(default=None, ge=1, le=200),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectServingStatusResponse:
    """Serving readiness; optional cursor/limit page the document list only (OPT424-015, D424-15).

    The summary fields always cover every active document, so paging shrinks the
    response but still verifies every graph. Without cursor and limit the response
    is unchanged and carries no next_cursor.
    """
    project = _get_scoped_project(session, project_id, context)
    paged = cursor is not None or limit is not None
    after: tuple[datetime, UUID] | None = None
    if cursor is not None:
        payload = decode_cursor(request.app.state.settings, namespace="serving-status", value=cursor)
        try:
            if payload.get("project") != str(project.id):
                raise ValueError("cursor_project_mismatch")
            after = (datetime.fromisoformat(str(payload["created_at"])), UUID(str(payload["id"])))
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
    manifests = list(session.scalars(_active_retrieval_manifest_query(project.id).order_by(ActiveVersionManifest.created_at.desc(), ActiveVersionManifest.id.desc())))
    document_manifests: list[ActiveVersionManifest] = []
    documents: list[ProjectServingDocumentStatus] = []
    for manifest in manifests:
        document = session.get(Document, manifest.document_id)
        version = session.get(DocumentVersion, manifest.document_version_id)
        if document is None or version is None or document.project_id != project.id or version.project_id != project.id:
            continue
        graph_job = session.scalar(
            select(GraphSyncJob)
            .where(GraphSyncJob.project_id == project.id, GraphSyncJob.document_version_id == manifest.document_version_id)
            .order_by(GraphSyncJob.created_at.desc())
            .limit(1)
        )
        chunk_count = _serving_manifest_chunk_count(session, manifest)
        # A completed historical job is not proof that the current graph still
        # matches the canonical source. Verify without mutating or querying LLMs.
        from app.domain.graph_projection import build_graph_projection
        from app.domain.graph_reconciliation import Neo4jProjectionStore
        actual = None
        try:
            projection = build_graph_projection(session, project, document, version)
            actual = Neo4jProjectionStore(get_settings()).read(projection, source_session=session)  # CHG-525: no second connection
            graph_verified = actual.matches(projection)
        except AppError:
            graph_verified = False
        document_manifests.append(manifest)
        documents.append(
            ProjectServingDocumentStatus(
                document_id=document.id,
                document_title=document.title,
                document_version_id=version.id,
                version_label=version.version_label,
                publication_generation=manifest.publication_generation,
                chunk_count=chunk_count,
                index_ready=manifest.index_ready,
                graph_sync_status="completed" if graph_verified else (graph_job.status if graph_job and graph_job.status in {"queued", "running", "failed", "cancelled"} else "failed"),
                graph_node_count=len(actual.graph["nodes"]) if actual else None,
                graph_edge_count=len(actual.graph["edges"]) if actual else None,
            )
        )
    ready_index_count = sum(1 for item in documents if item.index_ready)
    graph_ready_count = sum(1 for item in documents if item.graph_sync_status == "completed")
    readiness = "empty" if not documents else "ready" if ready_index_count == len(documents) and graph_ready_count == len(documents) else "partial"
    summary = {"project_id": project.id, "readiness": readiness, "active_document_count": len(documents), "ready_index_count": ready_index_count, "graph_ready_count": graph_ready_count}
    if not paged:
        return ProjectServingStatusResponse(**summary, documents=documents)
    page_size = limit or 50
    start = 0
    if after is not None:
        start = next((index for index, manifest in enumerate(document_manifests) if (manifest.created_at, manifest.id) < after), len(document_manifests))
    page = list(zip(document_manifests[start:start + page_size + 1], documents[start:start + page_size + 1]))
    next_cursor = None
    if len(page) > page_size:
        page = page[:page_size]
        last = page[-1][0]
        next_cursor = encode_cursor(request.app.state.settings, namespace="serving-status", payload={"project": str(project.id), "created_at": last.created_at.isoformat(), "id": str(last.id)})
    return ProjectServingStatusResponse(**summary, documents=[item for _manifest, item in page], next_cursor=next_cursor)


def _serving_manifest_chunk_count(session: Session, manifest: ActiveVersionManifest) -> int:
    build = session.get(EmbeddingBuild, manifest.embedding_build_id)
    if build is not None and build.document_version_id == manifest.document_version_id:
        return int(build.chunk_count or 0)
    return int(
        session.scalar(
            select(func.count(Chunk.id)).where(
                Chunk.project_id == manifest.project_id,
                Chunk.document_id == manifest.document_id,
                Chunk.document_version_id == manifest.document_version_id,
                Chunk.status == "active",
            )
        )
        or 0
    )


def run_chat_test_query(project_id: UUID, payload: ProjectChatQueryPayload, context: IdentityContext, session: Session) -> ProjectChatQueryResponse:
    """Chat-test answer for the internal Open Responses entry (CHG-434 ORESP434-001/002).

    The former `POST /projects/{project_id}/chat/query` route was removed (ORESP434-008);
    `api/routes/responses.py` is the only caller.
    """
    project = _get_scoped_project(session, project_id, context)
    conversation_id = payload.conversation_id or uuid4()
    if payload.scope_mode == "document_staging" and len(set(payload.document_version_ids or [])) != 1:
        raise AppError("document_version_scope_required", "Document chat requires exactly one document version", status_code=422)
    # Identity denial precedes even retrieval readiness resolution. An unavailable
    # index must not disguise a foreign conversation ID as a new conversation.
    require_conversation_identity(session, project_id=project.id, conversation_id=conversation_id,
        user_id=context.user_id, scope_mode=payload.scope_mode,
        requested_ids=set(payload.document_version_ids) if payload.document_version_ids else None)
    if payload.scope_mode == "document_staging":
        manifest_ids: set[UUID] = set()
        requested_ids = _resolve_document_staging_scope(session, project.id, payload.document_version_ids)
    else:
        _manifests, manifest_ids, requested_ids = _resolve_retrieval_scope(session, project.id, payload.document_version_ids)
    _ensure_conversation_can_continue(session, project.id, conversation_id, requested_ids, context.user_id, payload.scope_mode)
    started = perf_counter()
    # CHG-435 MTURN435-001..009: mode rule, earlier turns and the (rewritten) search question.
    conversation_mode, turn = chat_test_context(session, get_settings(), project, payload, user_id=context.user_id, conversation_id=conversation_id)
    asked_at = datetime.now(UTC)
    tuning = resolve_retrieval_tuning(session, project.id, top_k=payload.top_k, top_p=payload.top_p)  # CHG-486
    citations = (
        _search_document_staging_chunks(session, project.id, requested_ids, turn.search_question, tuning, source_channel="chat_test", actor_user_id=context.user_id)
        if payload.scope_mode == "document_staging"
        else _search_published_chunks(session, project.id, requested_ids, turn.search_question, tuning, source_channel="chat_test", actor_user_id=context.user_id)
    )
    status = "answered" if citations else "no_answer"
    chat_model = _select_chat_model(session, project) if citations else None
    provider_started = perf_counter()
    provider_result = None
    try:
        provider_result = _generate_citation_bound_answer(session, payload.question, citations, chat_model, turn.history, project_id=project.id)
        validate_citation_markers(provider_result.answer, len(citations))
    except AppError as exc:
        if chat_model is not None:
            record_model_usage(
                session,
                model=chat_model,
                usage_purpose="chat_test",
                source_channel="chat_test",
                status="failed",
                token_usage=provider_result.token_usage if provider_result is not None else None,
                error_code=exc.code,
                latency_ms=max(0, int((perf_counter() - provider_started) * 1000)),
                project_id=project.id,
                document_version_id=next(iter(requested_ids)) if len(requested_ids) == 1 else None,
                actor_user_id=context.user_id,
                metadata={"scope_mode": payload.scope_mode},
            )
            session.commit()
        raise
    answer, prompt_version, token_usage = provider_result.answer, provider_result.prompt_version, provider_result.token_usage
    answered_at = datetime.now(UTC)
    latency_ms = max(0, int((perf_counter() - started) * 1000))
    title = payload.conversation_title or _conversation_title(payload.question)
    record = ChatRecord(
        id=uuid4(),
        project_id=project.id,
        document_version_id=next(iter(requested_ids)) if len(requested_ids) == 1 else None,
        scope_mode=payload.scope_mode,
        conversation_id=conversation_id,
        conversation_title=title,
        selected_document_version_ids=[str(item) for item in sorted(requested_ids, key=str)],
        question=payload.question,
        answer=answer,
        reference_docs=[citation_persistence_payload(citation) for citation in citations],
        evaluation="not_evaluated",
        llm_model_id=chat_model.id if chat_model else None,
        embedding_model_id=None,
        prompt_version=prompt_version,
        system_prompt_source=provider_result.system_prompt_source,
        system_prompt_version_id=provider_result.system_prompt_version_id,
        system_prompt_content_hash=provider_result.system_prompt_content_hash,
        system_prompt_layers=provider_result.system_prompt_layers,
        token_usage=token_usage,
        latency_ms=latency_ms,
        retrieval_trace={**tuning.trace, "stages_ms": {**tuning.trace.get("stages_ms", {}),
                         "generation": max(0, int((perf_counter() - provider_started) * 1000))}},  # RTRACE486-001
        created_by=context.user_id,
        asked_at=asked_at,
        answered_at=answered_at,
        created_at=asked_at,
        previous_response_id=turn.previous_id,
        conversation_mode=conversation_mode,
        history_turns=turn.turns_used,
        history_truncated=turn.truncated,
        rewritten_query=turn.rewritten_query,
        rewrite_status=turn.rewrite_status,
    )
    session.add(record)
    session.flush([record])
    if chat_model is not None:
        record_model_usage(
            session,
            model=chat_model,
            usage_purpose="chat_test",
            source_channel="chat_test",
            status="success",
            token_usage=token_usage,
            latency_ms=max(0, int((perf_counter() - provider_started) * 1000)),
            project_id=project.id,
            document_version_id=record.document_version_id,
            chat_record_id=record.id,
            actor_user_id=context.user_id,
            metadata={"scope_mode": payload.scope_mode},
        )
    session.commit()
    session.refresh(record)
    compact = compact_citation_view(answer, citations)
    return ProjectChatQueryResponse(chat_record_id=record.id, conversation_id=conversation_id, conversation_title=title, answer=compact.answer or "", citations=compact.citations, manifest_version_ids=sorted(manifest_ids, key=str), selected_version_ids=sorted(requested_ids, key=str), status=status, retrieval_strategy="hybrid", prompt_version=prompt_version, system_prompt_source=provider_result.system_prompt_source, system_prompt_version_id=provider_result.system_prompt_version_id, system_prompt_content_hash=provider_result.system_prompt_content_hash, system_prompt_layers=provider_result.system_prompt_layers, llm_model_id=chat_model.id if chat_model else None, token_usage=token_usage, latency_ms=latency_ms, previous_response_id=turn.previous_id, conversation_mode=conversation_mode, context=turn.extension())


@router.get("/projects/{project_id}/chat/conversations", response_model=ProjectChatConversationPage)
def list_project_chat_conversations(
    project_id: UUID,
    request: Request,
    scope_mode: Literal["published", "document_staging"] = Query(...),
    document_version_id: UUID | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectChatConversationPage:
    project = _get_scoped_project(session, project_id, context)
    if scope_mode == "document_staging":
        if document_version_id is None:
            raise AppError("document_version_scope_required", "Document chat history requires a document version id", status_code=422)
        _authorize_document_staging_identity(session, project.id, document_version_id)
    elif document_version_id is not None:
        raise AppError("conversation_scope_invalid", "Published conversation history does not accept a document staging version", status_code=422)
    filters = [
        ChatRecord.project_id == project.id,
        ChatRecord.scope_mode == scope_mode,
        ChatRecord.deleted_at.is_(None),
    ]
    if scope_mode == "document_staging":
        filters.append(ChatRecord.document_version_id == document_version_id)
    filter_hash = cursor_filter_hash(
        {
            "project_id": project.id,
            "user_id": context.user_id,
            "scope_mode": scope_mode,
            "document_version_id": document_version_id,
        }
    )
    latest = (
        select(
            ChatRecord.conversation_id.label("conversation_id"),
            func.max(ChatRecord.created_at).label("updated_at"),
        )
        .where(*filters)
        .group_by(ChatRecord.conversation_id)
        .subquery()
    )
    page_query = select(latest.c.conversation_id, latest.c.updated_at)
    if cursor:
        cursor_payload = decode_cursor(request.app.state.settings, namespace="chat-conversations", value=cursor)
        if cursor_payload.get("filter") != filter_hash:
            raise AppError("cursor_scope_mismatch", "Cursor does not match the current conversation scope", status_code=422)
        try:
            cursor_time = datetime.fromisoformat(str(cursor_payload["updated_at"]))
            cursor_id = UUID(str(cursor_payload["conversation_id"]))
        except (KeyError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
        page_query = page_query.where(
            or_(
                latest.c.updated_at < cursor_time,
                (latest.c.updated_at == cursor_time) & (latest.c.conversation_id < cursor_id),
            )
        )
    identities = list(
        session.execute(
            page_query.order_by(latest.c.updated_at.desc(), latest.c.conversation_id.desc()).limit(limit + 1)
        )
    )
    has_more = len(identities) > limit
    identities = identities[:limit]
    conversation_ids = [row.conversation_id for row in identities]
    records = (
        list(
            session.scalars(
                select(ChatRecord)
                .where(*filters, ChatRecord.conversation_id.in_(conversation_ids))
                .order_by(ChatRecord.asked_at, ChatRecord.id)
            )
        )
        if conversation_ids
        else []
    )
    summaries = {item.id: item for item in _conversation_summaries(session, project.id, records, user_id=context.user_id, include_records=True)}
    items = [summaries[conversation_id] for conversation_id in conversation_ids if conversation_id in summaries]
    next_cursor = None
    if has_more and identities:
        last = identities[-1]
        next_cursor = encode_cursor(
            request.app.state.settings,
            namespace="chat-conversations",
            payload={
                "filter": filter_hash,
                "updated_at": last.updated_at.isoformat(),
                "conversation_id": str(last.conversation_id),
            },
        )
    return ProjectChatConversationPage(items=items, next_cursor=next_cursor, has_more=has_more)


@router.get("/projects/{project_id}/chat/conversations/{conversation_id}", response_model=ProjectChatConversationResponse)
def get_project_chat_conversation(
    project_id: UUID,
    conversation_id: UUID,
    scope_mode: Literal["published", "document_staging"] = Query(...),
    document_version_id: UUID | None = Query(default=None),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectChatConversationResponse:
    project = _get_scoped_project(session, project_id, context)
    records = _authorized_conversation_records(
        session,
        project_id=project.id,
        conversation_id=conversation_id,
        user_id=context.user_id,
        scope_mode=scope_mode,
        document_version_id=document_version_id,
        shared_read=True,
    )
    if not records:
        raise AppError("conversation_not_found", "Conversation was not found", status_code=404)
    summaries = _conversation_summaries(session, project.id, records, user_id=context.user_id, include_records=True)
    if not summaries:
        # A concurrent delete/identity conflict may invalidate the earlier read.
        raise AppError("conversation_not_found", "Conversation was not found", status_code=404)
    return summaries[0]


@router.get("/projects/{project_id}/chat/conversations/{conversation_id}/export.csv", response_model=None)
def export_project_chat_conversation(
    project_id: UUID,
    conversation_id: UUID,
    scope_mode: Literal["published", "document_staging"] = Query(...),
    document_version_id: UUID | None = Query(default=None),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> StreamingResponse:
    project = _get_scoped_project(session, project_id, context)
    records = _authorized_conversation_records(
        session,
        project_id=project.id,
        conversation_id=conversation_id,
        user_id=context.user_id,
        scope_mode=scope_mode,
        document_version_id=document_version_id,
    )
    if not records:
        raise AppError("conversation_not_found", "Conversation was not found", status_code=404)
    columns = [
        "conversation_id",
        "conversation_title",
        "scope_mode",
        "project_id",
        "document_version_id",
        "selected_document_version_ids",
        "record_id",
        "question",
        "answer",
        "asked_at",
        "answered_at",
        "citations",
        "evaluation",
        "revision_suggestion",
    ]
    hydrated_groups = hydrate_citation_groups(
        session,
        [row.reference_docs for row in records],
        project_id=project.id,
        allowed_version_ids=_record_version_ids(records),
    )
    compact_by_record_id = {
        row.id: compact_citation_view(row.answer, citations)
        for row, citations in zip(records, hydrated_groups, strict=True)
    }

    def stream_rows():
        yield "\ufeff" + _csv_row(columns)
        for row in records:
            compact = compact_by_record_id[row.id]
            yield _csv_row(
                [
                    row.conversation_id,
                    row.conversation_title,
                    row.scope_mode,
                    row.project_id,
                    row.document_version_id,
                    json.dumps(row.selected_document_version_ids or [], ensure_ascii=False),
                    row.id,
                    row.question,
                    compact.answer,
                    row.asked_at.isoformat(),
                    row.answered_at.isoformat() if row.answered_at else None,
                    json.dumps(compact.citations, ensure_ascii=False),
                    row.evaluation,
                    row.revision_suggestion,
                ]
            )

    return StreamingResponse(
        stream_rows(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="nomosmart-conversation-{conversation_id}.csv"'},
    )


@router.delete("/projects/{project_id}/chat/conversations/{conversation_id}", response_model=ProjectChatConversationDeleteResponse)
def delete_project_chat_conversation(
    project_id: UUID,
    conversation_id: UUID,
    request: Request,
    scope_mode: Literal["published", "document_staging"] = Query(...),
    document_version_id: UUID | None = Query(default=None),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ProjectChatConversationDeleteResponse:
    project = _get_scoped_project(session, project_id, context)
    records = _authorized_conversation_records(
        session,
        project_id=project.id,
        conversation_id=conversation_id,
        user_id=context.user_id,
        scope_mode=scope_mode,
        document_version_id=document_version_id,
    )
    if not records:
        raise AppError("conversation_not_found", "Conversation was not found", status_code=404)
    deleted_at = datetime.now(UTC)
    for record in records:
        record.deleted_at = deleted_at
        record.deleted_by = context.user_id
    add_audit(
        session,
        actor_user_id=context.user_id,
        action="project_chat.conversation.delete",
        resource_type="project_chat_conversation",
        resource_id=conversation_id,
        result="success",
        request_id=request.state.request_id,
        summary={
            "project_id": str(project.id),
            "scope_mode": scope_mode,
            "document_version_id": str(document_version_id) if document_version_id else None,
            "deleted_count": len(records),
        },
    )
    session.commit()
    return ProjectChatConversationDeleteResponse(conversation_id=conversation_id, deleted_count=len(records), deleted_at=deleted_at)


@router.post("/projects/{project_id}/chat/records/{record_id}/feedback", response_model=ProjectChatRecordResponse)
def update_project_chat_feedback(project_id: UUID, record_id: UUID, payload: ProjectChatFeedbackPayload, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ProjectChatRecordResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "chat_test", code="project_chat_test_required")  # CHG-514
    record = session.get(ChatRecord, record_id)
    if record is None or record.project_id != project.id or record.created_by != context.user_id:
        raise AppError("chat_record_not_found", "Chat record was not found", status_code=404)
    if record.deleted_at is not None:
        raise AppError("chat_record_not_found", "Chat record was not found", status_code=404)
    _authorized_conversation_records(session, project_id=project.id, conversation_id=record.conversation_id,
        user_id=context.user_id, scope_mode=record.scope_mode,
        document_version_id=record.document_version_id if record.scope_mode == "document_staging" else None)
    if payload.evaluation == "needs_revision" and not (payload.revision_suggestion or "").strip():
        raise AppError("revision_suggestion_required", "Revision suggestion is required", status_code=422)
    record.evaluation = payload.evaluation
    record.revision_suggestion = payload.revision_suggestion.strip() if payload.revision_suggestion else None
    session.add(
        ChatFeedbackEvent(
            id=uuid4(),
            project_id=project.id,
            chat_record_id=record.id,
            source="ui",
            feedback_value=payload.evaluation,
            comment=record.revision_suggestion,
            actor_user_id=context.user_id,
            created_at=datetime.now(UTC),
        )
    )
    session.commit()
    session.refresh(record)
    allowed_version_ids = _record_version_ids([record])
    hydrated = hydrate_citation_groups(
        session,
        [record.reference_docs],
        project_id=project.id,
        allowed_version_ids=allowed_version_ids,
    )[0]
    return _chat_record_response(record, citations=hydrated)


@router.post("/projects/{project_id}/chat/validation-runs", response_model=ValidationRunResponse, status_code=201)
def create_project_chat_validation_run(project_id: UUID, payload: ValidationRunCreatePayload, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ValidationRunResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "chat_test", code="project_chat_test_required")  # CHG-514
    if payload.scope_mode == "document_staging":
        selected_ids = _resolve_document_staging_scope(session, project.id, payload.selected_document_version_ids)
        if len(selected_ids) != 1:
            raise AppError(
                "document_version_scope_required",
                "Document validation requires exactly one document version",
                status_code=422,
            )
    else:
        _manifests, _manifest_ids, selected_ids = _resolve_retrieval_scope(session, project.id, payload.selected_document_version_ids)
    now = datetime.now(UTC)
    run_scope = "document_staging" if payload.scope_mode == "document_staging" else "project_chat"
    input_item_ids = [item.input_item_id or uuid4() for item in payload.questions]
    if len(set(input_item_ids)) != len(input_item_ids):
        raise AppError(
            "validation_input_item_duplicate",
            "Validation input_item_id values must be unique within a run",
            status_code=422,
        )
    max_attempts = get_settings().validation_max_attempts
    # CHG-436 MTVAL436-002: a malformed scenario refuses the whole file before anything is created.
    validate_scenarios(payload.questions, max_turns=get_settings().validation_scenario_max_turns)
    execution_manifest = _validation_execution_manifest(
        session,
        project=project,
        scope_mode=payload.scope_mode,
        selected_ids=selected_ids,
        max_attempts=max_attempts,
        retrieval_top_k=payload.retrieval_top_k,
        retrieval_top_p=payload.retrieval_top_p,
    )
    execution_manifest_hash = _canonical_json_hash(execution_manifest)
    run = ValidationRun(
        id=uuid4(),
        project_id=project.id,
        project_generation=project.work_generation,
        uploaded_file_name=payload.uploaded_file_name,
        status="queued",
        run_scope=run_scope,
        document_version_id=next(iter(selected_ids))
        if payload.scope_mode == "document_staging" and len(selected_ids) == 1
        else None,
        selected_document_ids=[str(item) for item in sorted(selected_ids, key=str)],
        execution_manifest=execution_manifest,
        execution_manifest_hash=execution_manifest_hash,
        max_attempts=max_attempts,
        total_count=len(payload.questions),
        completed_count=0,
        failed_count=0,
        created_by=context.user_id,
        created_at=now,
    )
    session.add(run)
    session.flush()
    for ordinal, (item, input_item_id) in enumerate(
        zip(payload.questions, input_item_ids, strict=True),
        start=1,
    ):
        row_scope = set(item.selected_document_ids or selected_ids)
        if not row_scope.issubset(selected_ids):
            raise AppError("validation_scope_denied", "CSV row selected documents must be within the fixed conversation scope", status_code=403)
        input_payload = {
            "question": item.question,
            "expected_answer": item.expected_answer,
            "expected_keywords": item.expected_keywords,
            "selected_document_ids": [
                str(value) for value in sorted(row_scope, key=str)
            ],
            "category": item.category,
            "priority": item.priority,
        }
        conversation_key = normalized_key(item.conversation_key)
        if conversation_key is not None:
            # Single-turn rows keep their previous content hash; scenario rows also bind their position.
            input_payload.update(conversation_key=conversation_key, turn=item.turn)
        session.add(
            ValidationRunItem(
                id=uuid4(),
                run_id=run.id,
                input_item_id=input_item_id,
                input_ordinal=ordinal,
                input_content_hash=_canonical_json_hash(input_payload),
                question=item.question,
                expected_answer=item.expected_answer,
                expected_keywords=item.expected_keywords,
                selected_document_ids=input_payload["selected_document_ids"],
                category=item.category,
                priority=item.priority,
                conversation_key=conversation_key,
                turn_index=item.turn if conversation_key is not None else None,
                status="pending",
                created_at=now,
            )
        )
    session.add(
        OutboxEvent(
            topic="validation.run.requested",
            aggregate_type="validation_run",
            aggregate_id=run.id,
            project_id=project.id,
            project_generation=project.work_generation,
            payload={
                "run_id": str(run.id),
                "project_id": str(project.id),
                "project_generation": project.work_generation,
                "execution_manifest_hash": execution_manifest_hash,
            },
            status="pending",
            attempts=0,
            available_at=now,
            created_at=now,
        )
    )
    session.commit()
    session.refresh(run)
    return _validation_run_response(session, run)


@router.get("/projects/{project_id}/chat/validation-runs", response_model=ValidationRunPage)
def list_project_chat_validation_runs(
    project_id: UUID,
    request: Request,
    scope_mode: Literal["published", "document_staging"] = Query(...),
    document_version_id: UUID | None = Query(default=None),
    status: str | None = Query(default=None, max_length=32),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationRunPage:
    project = _get_scoped_project(session, project_id, context)
    run_scope = "document_staging" if scope_mode == "document_staging" else "project_chat"
    if scope_mode == "document_staging":
        if document_version_id is None:
            raise AppError("document_version_scope_required", "Document validation history requires a document version id", status_code=422)
        _authorize_document_staging_identity(session, project.id, document_version_id)
    elif document_version_id is not None:
        raise AppError("validation_scope_invalid", "Published validation history does not accept a document staging version", status_code=422)
    filters = [
        ValidationRun.project_id == project.id,
        ValidationRun.created_by == context.user_id,
        ValidationRun.run_scope == run_scope,
    ]
    if document_version_id is not None:
        filters.append(ValidationRun.document_version_id == document_version_id)
    if status:
        filters.append(ValidationRun.status == status)
    filter_hash = cursor_filter_hash(
        {
            "project_id": project.id,
            "user_id": context.user_id,
            "run_scope": run_scope,
            "document_version_id": document_version_id,
            "status": status,
        }
    )
    statement = select(ValidationRun).where(*filters)
    if cursor:
        cursor_payload = decode_cursor(request.app.state.settings, namespace="validation-runs", value=cursor)
        if cursor_payload.get("filter") != filter_hash:
            raise AppError("cursor_scope_mismatch", "Cursor does not match the current validation scope", status_code=422)
        try:
            cursor_time = datetime.fromisoformat(str(cursor_payload["created_at"]))
            cursor_id = UUID(str(cursor_payload["run_id"]))
        except (KeyError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
        statement = statement.where(
            or_(
                ValidationRun.created_at < cursor_time,
                (ValidationRun.created_at == cursor_time) & (ValidationRun.id < cursor_id),
            )
        )
    runs = list(session.scalars(statement.order_by(ValidationRun.created_at.desc(), ValidationRun.id.desc()).limit(limit + 1)))
    has_more = len(runs) > limit
    runs = runs[:limit]
    next_cursor = None
    if has_more and runs:
        last = runs[-1]
        next_cursor = encode_cursor(
            request.app.state.settings,
            namespace="validation-runs",
            payload={"filter": filter_hash, "created_at": last.created_at.isoformat(), "run_id": str(last.id)},
        )
    # CHG-535 PERMAPI535-005 (Q5 A): the list carries run state and the scenario summary only; items come from /items.
    summaries = _validation_scenario_summaries(session, [run.id for run in runs])
    return ValidationRunPage(items=[_validation_run_metadata(run, scenario_summary=summaries.get(run.id)) for run in runs],
                             next_cursor=next_cursor, has_more=has_more)


VALIDATION_ITEM_IDS_MAX = 50


def _project_validation_run(session: Session, project_id: UUID, run_id: UUID, context: IdentityContext) -> ValidationRun:
    project = _get_scoped_project(session, project_id, context)
    run = session.get(ValidationRun, run_id)
    if run is None or run.project_id != project.id:
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    if run.created_by != context.user_id and session.get(ProjectOwner, (project.id, context.user_id)) is None:
        # CHG-535 PERMAPI535-004: a run the caller may not read is answered as not found, like the canonical route.
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    return run


@router.get("/projects/{project_id}/chat/validation-runs/{run_id}", response_model=ValidationRunResponse)
def get_project_chat_validation_run(
    project_id: UUID,
    run_id: UUID,
    view: Literal["full", "progress"] = Query(default="full"),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationRunResponse:
    run = _project_validation_run(session, project_id, run_id, context)
    return _validation_run_progress(session, run) if view == "progress" else _validation_run_response(session, run)


@router.get("/projects/{project_id}/chat/validation-runs/{run_id}/items", response_model=ValidationRunItemPage)
def get_project_chat_validation_run_items(
    project_id: UUID,
    run_id: UUID,
    item_ids: str = Query(..., min_length=1, max_length=4096),  # bounds parsing; the id count is checked below
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationRunItemPage:
    """CHG-518 API518-001: the full content of chosen items of one run (at most 50), for progress polling."""
    try:
        ids = list(dict.fromkeys(UUID(value.strip()) for value in item_ids.split(",") if value.strip()))
    except ValueError as exc:
        raise AppError("validation_error", "item_ids must be comma-separated item ids", status_code=422, details={"field": "item_ids"}) from exc
    if not ids or len(ids) > VALIDATION_ITEM_IDS_MAX:
        raise AppError("validation_error", f"item_ids must name 1 to {VALIDATION_ITEM_IDS_MAX} items", status_code=422, details={"field": "item_ids"})
    run = _project_validation_run(session, project_id, run_id, context)
    items = list(session.scalars(select(ValidationRunItem).where(ValidationRunItem.run_id == run.id, ValidationRunItem.id.in_(ids))
                                 .order_by(ValidationRunItem.input_ordinal, ValidationRunItem.id)))
    return ValidationRunItemPage(items=_validation_item_responses(session, run, items), next_cursor=None, has_more=False)


@router.get("/projects/{project_id}/chat/validation-runs/{run_id}/export.csv", response_model=None)
def export_project_chat_validation_run(
    project_id: UUID,
    run_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> StreamingResponse:
    project = _get_scoped_project(session, project_id, context)
    run = session.get(ValidationRun, run_id)
    if run is None or run.project_id != project.id:
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    if run.created_by != context.user_id and session.get(ProjectOwner, (project.id, context.user_id)) is None:
        # CHG-535 PERMAPI535-004: a run the caller may not read is answered as not found, like the canonical route.
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    items = list(
        session.scalars(
            select(ValidationRunItem)
            .where(ValidationRunItem.run_id == run.id)
            .order_by(
                ValidationRunItem.input_ordinal,
                ValidationRunItem.attempt,
                ValidationRunItem.id,
            )
        )
    )
    columns = [
        "run_id",
        "run_scope",
        "document_version_id",
        "run_status",
        "execution_manifest_hash",
        "item_id",
        "parent_item_id",
        "attempt",
        "is_current",
        "input_item_id",
        "input_ordinal",
        "input_content_hash",
        "question",
        "expected_answer",
        "expected_keywords",
        "selected_document_ids",
        "category",
        "priority",
        "answer",
        "citations",
        "chat_record_id",
        "item_status",
        "score",
        "evaluation_reason",
        "error_message",
        "error_code",
        "latency_ms",
        "token_usage",
        # CHG-436 MTVAL436-008: scenario columns, empty for single-turn rows.
        "conversation_key",
        "turn",
        "rewritten_query",
        "history_turns",
    ]
    records = _validation_chat_records(session, items)
    allowed_version_ids = _citation_version_ids([item.reference_docs for item in items])
    if run.document_version_id is not None:
        allowed_version_ids.add(run.document_version_id)
    hydrated_groups = hydrate_citation_groups(
        session,
        [item.reference_docs for item in items],
        project_id=run.project_id,
        allowed_version_ids=allowed_version_ids,
    )
    compact_by_item_id = {
        item.id: compact_citation_view(item.answer, citations)
        for item, citations in zip(items, hydrated_groups, strict=True)
    }

    def stream_rows():
        yield "\ufeff" + _csv_row(columns)
        for item in items:
            compact = compact_by_item_id[item.id]
            yield _csv_row(
                [
                    run.id,
                    run.run_scope,
                    run.document_version_id,
                    run.status,
                    run.execution_manifest_hash,
                    item.id,
                    item.parent_item_id,
                    item.attempt,
                    item.is_current,
                    item.input_item_id,
                    item.input_ordinal,
                    item.input_content_hash,
                    item.question,
                    item.expected_answer,
                    json.dumps(item.expected_keywords or [], ensure_ascii=False),
                    json.dumps(item.selected_document_ids or [], ensure_ascii=False),
                    item.category,
                    item.priority,
                    compact.answer,
                    json.dumps(compact.citations, ensure_ascii=False),
                    item.chat_record_id,
                    item.status,
                    item.score,
                    item.evaluation_reason,
                    item.error_message,
                    item.error_code,
                    item.latency_ms,
                    json.dumps(item.token_usage or {}, ensure_ascii=False),
                    item.conversation_key,
                    item.turn_index,
                    records[item.chat_record_id].rewritten_query if item.chat_record_id in records else None,
                    records[item.chat_record_id].history_turns if item.chat_record_id in records and item.conversation_key else None,
                ]
            )

    return StreamingResponse(
        stream_rows(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="nomosmart-validation-{run.id}.csv"'},
    )


@router.post("/projects/{project_id}/chat/validation-runs/{run_id}/cancel", response_model=ValidationCancellationResponse)
def cancel_project_chat_validation_run(
    project_id: UUID,
    run_id: UUID,
    request: Request,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationCancellationResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "chat_test", code="project_chat_test_required")  # CHG-514
    run = session.scalar(select(ValidationRun).where(ValidationRun.id == run_id).with_for_update())
    if run is None or run.project_id != project.id:
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    is_owner = session.get(ProjectOwner, (project.id, context.user_id)) is not None
    if run.created_by != context.user_id and not is_owner:
        raise AppError("validation_cancel_forbidden", "Only the creator or Project Owner may cancel this run", status_code=403)
    if run.status not in {"queued", "running"}:
        raise AppError("validation_run_not_cancellable", "Validation run is no longer cancellable", status_code=409)
    now = datetime.now(UTC)
    items = list(
        session.scalars(
            select(ValidationRunItem)
            .where(ValidationRunItem.run_id == run.id, ValidationRunItem.status.in_(("pending", "running")))
            .with_for_update()
        )
    )
    for item in items:
        item.status = "cancelled"
        item.error_message = None
    run.status = "cancelled"
    run.completed_at = now
    for event in session.scalars(
        select(OutboxEvent)
        .where(
            OutboxEvent.aggregate_type == "validation_run",
            OutboxEvent.aggregate_id == run.id,
            OutboxEvent.status.in_(("pending", "dispatching")),
        )
        .with_for_update()
    ):
        event.status = "cancelled"
        event.processed_at = now
        event.claim_token = None
        event.claimed_at = None
        event.lease_expires_at = None
    add_audit(
        session,
        actor_user_id=context.user_id,
        action="validation_run.cancel",
        resource_type="validation_run",
        resource_id=run.id,
        result="success",
        request_id=request.state.request_id,
        summary={"cancelled_item_count": len(items)},
    )
    session.commit()
    return ValidationCancellationResponse(
        validation_run_id=run.id,
        status=run.status,
        cancelled_item_count=len(items),
        completed_at=now,
    )


@router.post("/projects/{project_id}/chat/validation-runs/{run_id}/retry-failed", response_model=ValidationRunResponse)
def retry_failed_project_chat_validation_items(project_id: UUID, run_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> ValidationRunResponse:
    project = _get_scoped_project(session, project_id, context)
    require_project_operation(session, project.id, context.user_id, set(context.visible_project_ids), "chat_test", code="project_chat_test_required")  # CHG-514
    # CHG-520 VAL520-004: the row lock makes concurrent retries take turns; the second sees the queued run.
    run = session.scalar(select(ValidationRun).where(ValidationRun.id == run_id).with_for_update())
    if run is None or run.project_id != project.id:
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    if run.created_by != context.user_id:
        if session.get(ProjectOwner, (project.id, context.user_id)) is None:  # CHG-535 PERMAPI535-004
            raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
        raise AppError("validation_run_forbidden", "Validation run belongs to another user", status_code=403)
    if run.status in {"queued", "running"}:
        raise AppError("validation_retry_not_available", "Validation run is still running", status_code=409)
    current_items = list(session.scalars(select(ValidationRunItem).where(ValidationRunItem.run_id == run.id, ValidationRunItem.is_current.is_(True)).order_by(ValidationRunItem.input_ordinal, ValidationRunItem.id)))
    failed_items = [item for item in current_items if item.status in ("failed", "error", "blocked")]
    if not failed_items:
        raise AppError("validation_retry_not_available", "Validation run has no failed items to retry", status_code=409)
    retryable_items = [item for item in failed_items if item.attempt < run.max_attempts]
    # CHG-436 MTVAL436-005 / D436-02: a scenario re-runs from its earliest failed turn to its end,
    # because every later turn continues from the answer being replaced.
    restart_turn: dict[str, int] = {}
    for item in retryable_items:
        if item.conversation_key is not None:
            restart_turn[item.conversation_key] = min(restart_turn.get(item.conversation_key, item.turn_index), item.turn_index)
    chosen = {item.id for item in retryable_items}
    retryable_items = [item for item in current_items if item.id in chosen or (
        item.conversation_key in restart_turn and item.turn_index >= restart_turn[item.conversation_key])]
    if not retryable_items:
        raise AppError(
            "validation_retry_limit_reached",
            "Validation run items have reached the configured maximum attempts",
            status_code=409,
        )
    now = datetime.now(UTC)
    for item in retryable_items:
        item.is_current = False
        session.add(
            ValidationRunItem(
                id=uuid4(),
                run_id=run.id,
                parent_item_id=item.parent_item_id or item.id,
                attempt=item.attempt + 1,
                is_current=True,
                input_item_id=item.input_item_id,
                input_ordinal=item.input_ordinal,
                input_content_hash=item.input_content_hash,
                question=item.question,
                expected_answer=item.expected_answer,
                expected_keywords=item.expected_keywords,
                selected_document_ids=item.selected_document_ids,
                category=item.category,
                priority=item.priority,
                conversation_key=item.conversation_key,
                turn_index=item.turn_index,
                reference_docs=[],
                status="pending",
                created_at=now,
            )
        )
    completed_count = session.scalar(select(func.count()).select_from(ValidationRunItem).where(ValidationRunItem.run_id == run.id, ValidationRunItem.is_current.is_(True), ValidationRunItem.status.in_(("passed", "needs_review", "completed", "skipped")))) or 0
    run.status = "queued"
    run.completed_count = int(completed_count)
    run.failed_count = len([item for item in failed_items if item.id not in {retried.id for retried in retryable_items}])
    run.completed_at = None
    session.add(OutboxEvent(topic="validation.run.requested", aggregate_type="validation_run", aggregate_id=run.id, project_id=project.id, project_generation=project.work_generation, payload={"run_id": str(run.id), "project_id": str(project.id), "project_generation": project.work_generation, "retry": "failed", "execution_manifest_hash": run.execution_manifest_hash}, status="pending", attempts=0, available_at=now, created_at=now))
    session.commit()
    session.refresh(run)
    return _validation_run_response(session, run)


@router.get("/validation-runs", response_model=ValidationRunPage)
def list_validation_runs(
    request: Request,
    project_id: UUID | None = None,
    scope_mode: Literal["published", "document_staging"] | None = None,
    document_version_id: UUID | None = None,
    status: str | None = Query(default=None, max_length=32),
    cursor: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationRunPage:
    owner_project_ids = select(ProjectOwner.project_id).where(ProjectOwner.user_id == context.user_id)
    filters = [
        ValidationRun.project_id.in_(context.visible_project_ids),
        or_(ValidationRun.created_by == context.user_id, ValidationRun.project_id.in_(owner_project_ids)),
    ]
    if project_id is not None:
        if project_id not in context.visible_project_ids:
            raise AppError("project_scope_denied", "Project is outside the authorized scope", status_code=403)
        filters.append(ValidationRun.project_id == project_id)
    if scope_mode:
        filters.append(ValidationRun.run_scope == ("document_staging" if scope_mode == "document_staging" else "project_chat"))
    if document_version_id:
        filters.append(ValidationRun.document_version_id == document_version_id)
    if status:
        filters.append(ValidationRun.status == status)
    filter_hash = cursor_filter_hash(
        {
            "actor": context.user_id,
            "project_id": project_id,
            "scope_mode": scope_mode,
            "document_version_id": document_version_id,
            "status": status,
        }
    )
    statement = select(ValidationRun).where(*filters)
    if cursor:
        payload = decode_cursor(request.app.state.settings, namespace="validation-run-inventory", value=cursor)
        if payload.get("filter") != filter_hash:
            raise AppError("cursor_scope_mismatch", "Cursor does not match the current validation filters", status_code=422)
        try:
            cursor_time = datetime.fromisoformat(str(payload["created_at"]))
            cursor_id = UUID(str(payload["id"]))
        except (KeyError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
        statement = statement.where(
            or_(
                ValidationRun.created_at < cursor_time,
                (ValidationRun.created_at == cursor_time) & (ValidationRun.id < cursor_id),
            )
        )
    rows = list(session.scalars(statement.order_by(ValidationRun.created_at.desc(), ValidationRun.id.desc()).limit(limit + 1)))
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(
            request.app.state.settings,
            namespace="validation-run-inventory",
            payload={"filter": filter_hash, "created_at": last.created_at.isoformat(), "id": str(last.id)},
        )
    return ValidationRunPage(items=[_validation_run_metadata(run) for run in rows], next_cursor=next_cursor, has_more=has_more)


@router.get("/validation-runs/{run_id}/items", response_model=ValidationRunItemPage)
def list_validation_run_items(
    run_id: UUID,
    request: Request,
    status: str | None = Query(default=None, max_length=32),
    category: str | None = Query(default=None, max_length=100),
    priority: str | None = Query(default=None, max_length=32),
    current_only: bool = Query(default=False),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationRunItemPage:
    run = _authorized_validation_run(session, run_id, context)
    filters = [ValidationRunItem.run_id == run.id]
    if status:
        filters.append(ValidationRunItem.status == status)
    if category:
        filters.append(ValidationRunItem.category == category)
    if priority:
        filters.append(ValidationRunItem.priority == priority)
    if current_only:
        filters.append(ValidationRunItem.is_current.is_(True))
    filter_hash = cursor_filter_hash(
        {
            "actor": context.user_id,
            "run_id": run.id,
            "status": status,
            "category": category,
            "priority": priority,
            "current_only": current_only,
        }
    )
    statement = select(ValidationRunItem).where(*filters)
    if cursor:
        payload = decode_cursor(request.app.state.settings, namespace="validation-run-items", value=cursor)
        if payload.get("filter") != filter_hash:
            raise AppError("cursor_scope_mismatch", "Cursor does not match the current validation item filters", status_code=422)
        try:
            cursor_time = datetime.fromisoformat(str(payload["created_at"]))
            cursor_id = UUID(str(payload["id"]))
        except (KeyError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
        statement = statement.where(
            or_(
                ValidationRunItem.created_at > cursor_time,
                (ValidationRunItem.created_at == cursor_time) & (ValidationRunItem.id > cursor_id),
            )
        )
    rows = list(session.scalars(statement.order_by(ValidationRunItem.created_at, ValidationRunItem.id).limit(limit + 1)))
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(
            request.app.state.settings,
            namespace="validation-run-items",
            payload={"filter": filter_hash, "created_at": last.created_at.isoformat(), "id": str(last.id)},
        )
    allowed_version_ids = _citation_version_ids([item.reference_docs for item in rows])
    if run.document_version_id is not None:
        allowed_version_ids.add(run.document_version_id)
    hydrated_groups = hydrate_citation_groups(
        session,
        [item.reference_docs for item in rows],
        project_id=run.project_id,
        allowed_version_ids=allowed_version_ids,
    )
    return ValidationRunItemPage(
        items=[
            _validation_item_response(item, citations=citations)
            for item, citations in zip(rows, hydrated_groups, strict=True)
        ],
        next_cursor=next_cursor, has_more=has_more,
    )


@router.get("/validation-runs/{run_id}", response_model=ValidationRunResponse)
def get_validation_run(
    run_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationRunResponse:
    return _validation_run_metadata(_authorized_validation_run(session, run_id, context))


@router.get("/validation-runs/{run_id}/export.csv", response_model=None)
def export_validation_run(
    run_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> StreamingResponse:
    run = _authorized_validation_run(session, run_id, context)
    return export_project_chat_validation_run(
        project_id=run.project_id,
        run_id=run.id,
        context=context,
        session=session,
    )


@router.post("/validation-runs/{run_id}/retry-failed", response_model=ValidationRunResponse)
def retry_failed_validation_items(
    run_id: UUID,
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> ValidationRunResponse:
    run = _authorized_validation_run(session, run_id, context)
    if run.created_by != context.user_id:
        raise AppError("validation_retry_forbidden", "Only the run creator may retry failed items", status_code=403)
    return retry_failed_project_chat_validation_items(
        project_id=run.project_id,
        run_id=run.id,
        context=context,
        session=session,
    )


@router.get("/notifications", response_model=NotificationPage)
def list_notifications(
    request: Request,
    notification_type: str | None = Query(default=None, max_length=100),
    severity: str | None = Query(default=None, max_length=32),
    is_read: bool | None = Query(default=None),
    resolved: bool | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    context: IdentityContext = Depends(get_identity_context),
    session: Session = Depends(get_db),
) -> NotificationPage:
    filter_hash = cursor_filter_hash(
        {
            "actor": context.user_id,
            "notification_type": notification_type,
            "severity": severity,
            "is_read": is_read,
            "resolved": resolved,
        }
    )
    statement = _notification_scope_query(context)
    if notification_type:
        statement = statement.where(Notification.notification_type == notification_type)
    if severity:
        statement = statement.where(Notification.severity == severity)
    if is_read is not None:
        statement = statement.where(Notification.is_read.is_(is_read))
    if resolved is not None:
        statement = statement.where(Notification.resolved_at.is_not(None) if resolved else Notification.resolved_at.is_(None))
    if cursor:
        payload = decode_cursor(request.app.state.settings, namespace="notifications", value=cursor)
        if payload.get("filter") != filter_hash:
            raise AppError("cursor_scope_mismatch", "Cursor does not match the current notification filters", status_code=422)
        try:
            cursor_time = datetime.fromisoformat(str(payload["created_at"]))
            cursor_id = UUID(str(payload["id"]))
        except (KeyError, ValueError) as exc:
            raise AppError("cursor_invalid", "Cursor is invalid or no longer applies", status_code=422) from exc
        statement = statement.where(
            or_(
                Notification.created_at < cursor_time,
                (Notification.created_at == cursor_time) & (Notification.id < cursor_id),
            )
        )
    rows = list(session.scalars(statement.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit + 1)))
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(
            request.app.state.settings,
            namespace="notifications",
            payload={"filter": filter_hash, "created_at": last.created_at.isoformat(), "id": str(last.id)},
        )
    return NotificationPage(items=rows, next_cursor=next_cursor, has_more=has_more)


@router.get("/notifications/unread-count", response_model=NotificationCountResponse)
def notification_unread_count(context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> NotificationCountResponse:
    unread_count = session.scalar(select(func.count()).select_from(_notification_scope_query(context).where(Notification.is_read.is_(False)).subquery())) or 0
    return NotificationCountResponse(unread_count=int(unread_count))


@router.post("/notifications/{notification_id}/read", response_model=NotificationResponse)
def mark_notification_read(notification_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Notification:
    notification = _scoped_notification(session, notification_id, context)
    notification.is_read = True
    session.commit()
    session.refresh(notification)
    return notification


@router.post("/notifications/read-all", response_model=NotificationCountResponse)
def mark_all_notifications_read(context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> NotificationCountResponse:
    notifications = list(session.scalars(_notification_scope_query(context).where(Notification.is_read.is_(False))))
    for notification in notifications:
        notification.is_read = True
    session.commit()
    return NotificationCountResponse(unread_count=0)


@router.post("/notifications/{notification_id}/resolve", response_model=NotificationResponse)
def resolve_notification(notification_id: UUID, context: IdentityContext = Depends(get_identity_context), session: Session = Depends(get_db)) -> Notification:
    from app.domain.notifications import notification_resolution_policy
    notification = _scoped_notification(session, notification_id, context)
    if notification.resolved_at is not None:
        return notification
    if not notification_resolution_policy(notification)[0]:
        raise AppError("notification_business_action_required", "Complete the related business action before resolving this notification", status_code=409)
    notification.is_read = True
    notification.resolved_at = datetime.now(UTC)
    notification.resolved_reason = "manual:informational_acknowledgement"
    session.commit()
    session.refresh(notification)
    return notification


def _notification_scope_query(context: IdentityContext):
    project_filters = [Notification.project_id.is_(None)]
    if context.visible_project_ids:
        project_filters.append(Notification.project_id.in_(context.visible_project_ids))
    return select(Notification).where(Notification.recipient_user_id == context.user_id, or_(*project_filters))


def _scoped_notification(session: Session, notification_id: UUID, context: IdentityContext) -> Notification:
    notification = session.scalar(_notification_scope_query(context).where(Notification.id == notification_id).with_for_update())
    if (
        notification is None
        or notification.recipient_user_id != context.user_id
        or (notification.project_id is not None and notification.project_id not in context.visible_project_ids)
    ):
        raise AppError("notification_not_found", "Notification was not found", status_code=404)
    return notification


def _authorize_document_staging_identity(
    session: Session,
    project_id: UUID,
    document_version_id: UUID,
) -> DocumentVersion:
    version = session.get(DocumentVersion, document_version_id)
    if version is None or version.project_id != project_id:
        raise AppError(
            "retrieval_scope_denied",
            "Document version is not in the authorized project",
            status_code=403,
        )
    document = session.get(Document, version.document_id)
    if document is None or document.project_id != project_id or document.is_deleted:
        raise AppError(
            "retrieval_scope_denied",
            "Document version is not attached to a non-deleted document in the authorized project",
            status_code=403,
        )
    return version


def _ensure_conversation_can_continue(session: Session, project_id: UUID, conversation_id: UUID, requested_ids: set[UUID], user_id: UUID, scope_mode: str) -> None:
    identity = require_conversation_identity(session, project_id=project_id, conversation_id=conversation_id,
        user_id=user_id, scope_mode=scope_mode, requested_ids=requested_ids)
    if identity is not None:
        eligible = (_staging_continuable_version_ids(session, project_id, requested_ids)
                    if scope_mode == "document_staging" else _active_version_ids(session, project_id))
        if not requested_ids or not requested_ids.issubset(eligible):
            raise AppError("conversation_read_only", "Conversation retrieval scope is no longer available", status_code=403)


def _conversation_title(question: str) -> str:
    normalized = " ".join(question.split())
    return normalized[:80] or "新對話"


def _uuid_or_none(value: str) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _authorized_conversation_records(
    session: Session,
    *,
    project_id: UUID,
    conversation_id: UUID,
    user_id: UUID,
    scope_mode: str,
    document_version_id: UUID | None,
    shared_read: bool = False,
) -> list[ChatRecord]:
    filters = [
        ChatRecord.project_id == project_id,
        ChatRecord.conversation_id == conversation_id,
        ChatRecord.scope_mode == scope_mode,
        ChatRecord.deleted_at.is_(None),
    ]
    if scope_mode == "document_staging":
        if document_version_id is None:
            raise AppError("document_version_scope_required", "Document conversation requires a document version id", status_code=422)
        _authorize_document_staging_identity(session, project_id, document_version_id)
        filters.append(ChatRecord.document_version_id == document_version_id)
    elif document_version_id is not None:
        raise AppError("conversation_scope_invalid", "Published conversation does not accept a document staging version", status_code=422)
    if not shared_read:
        lock_conversation(session, conversation_id)
    identity = conversation_identities(session, [conversation_id]).get(conversation_id)
    if identity is None:
        raise AppError("conversation_not_found", "Conversation was not found", status_code=404)
    validate_visible_identity(identity, project_id=project_id, scope_mode=scope_mode, document_version_id=document_version_id)
    if not shared_read and identity.creator_id != user_id:
        raise AppError("conversation_read_only", "Only the conversation creator may change it", status_code=403)
    return list(
        session.scalars(
            select(ChatRecord)
            .where(*filters)
            .order_by(ChatRecord.asked_at, ChatRecord.id)
            .execution_options(populate_existing=True)
        )
    )


def _csv_row(values: list | tuple) -> str:
    return csv_row(["" if value is None else str(value) for value in values])


def _conversation_summaries(session: Session, project_id: UUID, records: list[ChatRecord], *, user_id: UUID | None = None, include_records: bool = False) -> list[ProjectChatConversationResponse]:
    identities = conversation_identities(session, list({record.conversation_id for record in records}))
    # Never partially expose mixed-author/scope history selected by a narrower query.
    records = [record for record in records if identities[record.conversation_id].valid
               and identities[record.conversation_id].project_ids == {project_id}]
    names = dict(session.execute(select(User.id, User.display_name).where(
        User.id.in_({record.created_by for record in records}))).all()) if records else {}
    active_ids = _active_version_ids(session, project_id)
    hydrated_by_record_id: dict[UUID, list] = {}
    if include_records and records:
        hydrated_groups = hydrate_citation_groups(
            session,
            [record.reference_docs for record in records],
            project_id=project_id,
            allowed_version_ids=_record_version_ids(records),
        )
        hydrated_by_record_id = {
            record.id: citations
            for record, citations in zip(records, hydrated_groups, strict=True)
        }
    grouped: dict[UUID, list[ChatRecord]] = {}
    for record in records:
        grouped.setdefault(record.conversation_id, []).append(record)
    responses: list[ProjectChatConversationResponse] = []
    for conversation_id, rows in grouped.items():
        ordered = sorted(rows, key=lambda row: row.asked_at)
        latest = max(ordered, key=lambda row: row.created_at)
        creator_id = identities[conversation_id].creator_id
        is_mine = creator_id is not None and creator_id == user_id
        selected_ids = sorted(_uuid_set(latest.selected_document_version_ids), key=str)
        continuable_ids = (
            _staging_continuable_version_ids(session, project_id, set(selected_ids))
            if latest.scope_mode == "document_staging"
            else active_ids
        )
        responses.append(
            ProjectChatConversationResponse(
                id=conversation_id,
                title=latest.conversation_title or _conversation_title(ordered[0].question),
                scope_mode=latest.scope_mode,
                selected_document_version_ids=selected_ids,
                message_count=len(ordered),
                updated_at=latest.created_at,
                can_continue=is_mine and bool(selected_ids) and set(selected_ids).issubset(continuable_ids),
                created_by_user_id=creator_id,
                created_by_display_name=names.get(creator_id),
                is_mine=is_mine,
                can_delete=is_mine,
                can_evaluate=is_mine,
                can_export=is_mine,
                read_only_reason=("not_conversation_creator" if not is_mine else
                                  "retrieval_scope_unavailable" if not selected_ids or not set(selected_ids).issubset(continuable_ids) else None),
                conversation_mode=ordered[0].conversation_mode or "single",
                latest_record_id=latest.id,
                records=[_chat_record_response(row, citations=hydrated_by_record_id.get(row.id)) for row in ordered] if include_records else [],
            )
        )
    return sorted(responses, key=lambda item: item.updated_at, reverse=True)


def _staging_continuable_version_ids(
    session: Session,
    project_id: UUID,
    selected_ids: set[UUID],
) -> set[UUID]:
    if not selected_ids:
        return set()
    versions = list(
        session.scalars(
            select(DocumentVersion)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                Document.project_id == project_id,
                Document.is_deleted.is_(False),
                DocumentVersion.id.in_(selected_ids),
            )
        )
    )
    continuable: set[UUID] = set()
    for version in versions:
        chunk_count = int(
            session.scalar(
                select(func.count())
                .select_from(Chunk)
                .where(Chunk.document_version_id == version.id, Chunk.status == "active")
            )
            or 0
        )
        _status, ready, _details = chunk_artifact_state(version, chunk_count, session=session)
        if ready:
            continuable.add(version.id)
    return continuable


def _record_version_ids(records: list[ChatRecord]) -> set[UUID]:
    version_ids: set[UUID] = set()
    for record in records:
        version_ids.update(_uuid_set(record.selected_document_version_ids))
        if record.document_version_id is not None:
            version_ids.add(record.document_version_id)
    return version_ids


def _citation_version_ids(citation_groups: list[list | None]) -> set[UUID]:
    version_ids: set[UUID] = set()
    for citations in citation_groups:
        for citation in citations or []:
            raw_version_id = (
                citation.get("document_version_id")
                if isinstance(citation, dict)
                else getattr(citation, "document_version_id", None)
            )
            version_id = _uuid_or_none(raw_version_id)
            if version_id is not None:
                version_ids.add(version_id)
    return version_ids


def _chat_record_response(record: ChatRecord, *, citations: list | None = None) -> ProjectChatRecordResponse:
    compact = compact_citation_view(
        record.answer,
        record.reference_docs if citations is None else citations,
    )
    return ProjectChatRecordResponse(
        id=record.id,
        conversation_id=record.conversation_id,
        conversation_title=record.conversation_title,
        scope_mode=record.scope_mode,
        selected_document_version_ids=sorted(_uuid_set(record.selected_document_version_ids), key=str),
        question=record.question,
        answer=compact.answer,
        citations=[ProjectChatCitation(**citation) if isinstance(citation, dict) else citation for citation in compact.citations],
        evaluation=record.evaluation,
        revision_suggestion=record.revision_suggestion,
        llm_model_id=record.llm_model_id,
        prompt_version=record.prompt_version,
        system_prompt_source=record.system_prompt_source,
        system_prompt_version_id=record.system_prompt_version_id,
        system_prompt_content_hash=record.system_prompt_content_hash,
        system_prompt_layers=record.system_prompt_layers,
        token_usage=record.token_usage,
        latency_ms=record.latency_ms,
        asked_at=record.asked_at,
        answered_at=record.answered_at,
        previous_response_id=record.previous_response_id,
        history_turns=record.history_turns or 0,
        history_truncated=bool(record.history_truncated),
        rewritten_query=record.rewritten_query,
        rewrite_status=record.rewrite_status or "not_needed",
    )


def _canonical_json_hash(value: dict | list) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _prompt_manifest(prompt) -> dict:
    return {
        "content": prompt.content,
        "source": prompt.source,
        "version_id": str(prompt.version_id) if prompt.version_id else None,
        "content_hash": prompt.content_hash,
        "layers": prompt.metadata(),
    }


def _validation_execution_manifest(
    session: Session,
    *,
    project: Project,
    scope_mode: str,
    selected_ids: set[UUID],
    max_attempts: int,
    retrieval_top_k: int | None = None,
    retrieval_top_p: float | None = None,
) -> dict:
    chat_model = _select_chat_model(session, project)
    embedding_model = (
        session.get(AIModel, project.embedding_model_id)
        if project.embedding_model_id
        else None
    )
    if (
        embedding_model is None
        or embedding_model.deleted_at is not None
        or not embedding_model.is_active
    ):
        raise AppError(
            "model_configuration_required",
            "An active Embedding Model is required to create a validation run",
            status_code=409,
        )
    judge_model = session.scalar(
        select(AIModel).where(
            AIModel.model_type == "Judge",
            AIModel.is_active.is_(True),
            AIModel.is_default.is_(True),
            AIModel.deleted_at.is_(None),
        )
    )
    if judge_model is None:
        judge_model = session.scalar(
            select(AIModel).where(
                AIModel.model_type == "Judge",
                AIModel.is_active.is_(True),
                AIModel.deleted_at.is_(None),
            )
        )
    chat_prompt = resolve_system_prompt(
        session,
        model=chat_model,
        model_type="Chat",
        project_id=project.id,  # CHG-510 PRMT510-003
    )
    judge_prompt = (
        resolve_system_prompt(session, model=judge_model, model_type="Judge")
        if judge_model is not None
        else None
    )
    return {
        "manifest_version": "validation-v1",
        "state": "available",
        "project_id": str(project.id),
        "project_generation": project.work_generation,
        "scope_mode": scope_mode,
        "selected_document_version_ids": [
            str(item) for item in sorted(selected_ids, key=str)
        ],
        "chat_model_id": str(chat_model.id),
        "embedding_model_id": str(embedding_model.id),
        "judge_model_id": str(judge_model.id) if judge_model else None,
        "chat_prompt": _prompt_manifest(chat_prompt),
        "judge_prompt": _prompt_manifest(judge_prompt) if judge_prompt else None,
        "retrieval_strategy": "hybrid",
        # CHG-486 TOPKP486-003: K, P and the minimum score are frozen at creation; reranking is decided per item.
        **_validation_retrieval_values(session, retrieval_top_k, retrieval_top_p),
        "max_attempts": max_attempts,
    }


def _validation_retrieval_values(session: Session, top_k: int | None, top_p: float | None) -> dict:
    from app.domain.system_parameter_store import question_answering_settings

    qa = question_answering_settings(session)
    return {"retrieval_top_k": int(top_k if top_k is not None else qa["retrieval_top_k"]),
            "retrieval_top_p": float(top_p if top_p is not None else qa["retrieval_top_p"]),
            "retrieval_rerank_min_score": float(qa["retrieval_rerank_min_score"])}


def _public_validation_manifest(manifest: dict | None) -> dict:
    public_manifest = json.loads(json.dumps(manifest or {}))
    for key in ("chat_prompt", "judge_prompt"):
        prompt = public_manifest.get(key)
        if isinstance(prompt, dict):
            prompt.pop("content", None)
    return public_manifest


def _validation_item_responses(session: Session, run: ValidationRun, items: list[ValidationRunItem]) -> list[ValidationRunItemResponse]:
    allowed_version_ids = _citation_version_ids([item.reference_docs for item in items])
    if run.document_version_id is not None:
        allowed_version_ids.add(run.document_version_id)
    hydrated_groups = hydrate_citation_groups(
        session,
        [item.reference_docs for item in items],
        project_id=run.project_id,
        allowed_version_ids=allowed_version_ids,
    )
    records = _validation_chat_records(session, items)
    return [
        _validation_item_response(item, citations=citations, record=records.get(item.chat_record_id))
        for item, citations in zip(items, hydrated_groups, strict=True)
    ]


def _validation_scenario_summaries(session: Session, run_ids: list[UUID]) -> dict[UUID, dict[str, Any] | None]:
    """Scenario summaries of several runs from one read of their current items' keys and statuses."""
    if not run_ids:
        return {}
    grouped: dict[UUID, list[Any]] = {run_id: [] for run_id in run_ids}
    for row in session.execute(select(ValidationRunItem.run_id, ValidationRunItem.status, ValidationRunItem.conversation_key)
                               .where(ValidationRunItem.run_id.in_(run_ids), ValidationRunItem.is_current.is_(True))):
        grouped[row.run_id].append(row)
    return {run_id: scenario_summary(rows) for run_id, rows in grouped.items()}


def _validation_run_progress(session: Session, run: ValidationRun) -> ValidationRunResponse:
    """CHG-518 API518-001: run state and every current item's id and status, without item content."""
    rows = session.execute(select(ValidationRunItem.id, ValidationRunItem.status, ValidationRunItem.conversation_key)
                           .where(ValidationRunItem.run_id == run.id, ValidationRunItem.is_current.is_(True))
                           .order_by(ValidationRunItem.input_ordinal, ValidationRunItem.id)).all()
    return _validation_run_metadata(run, item_states=[{"id": row.id, "status": row.status} for row in rows],
                                    scenario_summary=scenario_summary(rows))


def _validation_run_response(session: Session, run: ValidationRun) -> ValidationRunResponse:
    items = list(session.scalars(select(ValidationRunItem).where(ValidationRunItem.run_id == run.id, ValidationRunItem.is_current.is_(True)).order_by(ValidationRunItem.input_ordinal, ValidationRunItem.id)))
    return _validation_run_metadata(run, items=_validation_item_responses(session, run, items), scenario_summary=scenario_summary(items))


def _validation_run_metadata(run: ValidationRun, *, items: list[ValidationRunItemResponse] | None = None, **extra: Any) -> ValidationRunResponse:
    return ValidationRunResponse(
        id=run.id,
        project_id=run.project_id,
        uploaded_file_name=run.uploaded_file_name,
        status=run.status,
        run_scope=run.run_scope,
        selected_document_ids=sorted(_uuid_set(run.selected_document_ids), key=str),
        execution_manifest=_public_validation_manifest(run.execution_manifest),
        execution_manifest_hash=run.execution_manifest_hash,
        max_attempts=run.max_attempts,
        total_count=run.total_count,
        completed_count=run.completed_count,
        failed_count=run.failed_count,
        created_at=run.created_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        items=items or [],
        **extra,
    )


def _validation_chat_records(session: Session, items: list[ValidationRunItem]) -> dict[UUID, ChatRecord]:
    ids = [item.chat_record_id for item in items if item.chat_record_id is not None]
    return {record.id: record for record in session.scalars(select(ChatRecord).where(ChatRecord.id.in_(ids)))} if ids else {}


def _validation_item_response(item: ValidationRunItem, *, citations: list | None = None, record: ChatRecord | None = None) -> ValidationRunItemResponse:
    compact = compact_citation_view(
        item.answer,
        item.reference_docs if citations is None else citations,
    )
    return ValidationRunItemResponse(
        id=item.id,
        parent_item_id=item.parent_item_id,
        attempt=item.attempt,
        is_current=item.is_current,
        input_item_id=item.input_item_id,
        input_ordinal=item.input_ordinal,
        input_content_hash=item.input_content_hash,
        question=item.question,
        expected_answer=item.expected_answer,
        expected_keywords=item.expected_keywords,
        selected_document_ids=sorted(_uuid_set(item.selected_document_ids), key=str),
        category=item.category,
        priority=item.priority,
        answer=compact.answer,
        citations=[ProjectChatCitation(**citation) if isinstance(citation, dict) else citation for citation in compact.citations],
        chat_record_id=item.chat_record_id,
        status=item.status,
        score=float(item.score) if item.score is not None else None,
        evaluation_reason=item.evaluation_reason,
        error_message=item.error_message,
        error_code=item.error_code,
        latency_ms=item.latency_ms,
        token_usage=item.token_usage,
        retrieval_trace=item.retrieval_trace,
        system_prompt_source=item.system_prompt_source,
        system_prompt_version_id=item.system_prompt_version_id,
        system_prompt_content_hash=item.system_prompt_content_hash,
        system_prompt_layers=item.system_prompt_layers,
        conversation_key=item.conversation_key,
        turn=item.turn_index,
        history_turns=record.history_turns if record is not None else 0,
        rewritten_query=record.rewritten_query if record is not None else None,
        rewrite_status=record.rewrite_status if record is not None else "not_needed",
    )


def _authorized_validation_run(session: Session, run_id: UUID, context: IdentityContext) -> ValidationRun:
    run = session.get(ValidationRun, run_id)
    if run is None or run.project_id not in context.visible_project_ids:
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    project = session.get(Project, run.project_id)
    if project is None or project.status != "active":
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    if run.created_by != context.user_id and session.get(ProjectOwner, (run.project_id, context.user_id)) is None:
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    if run.run_scope == "document_staging":
        if run.document_version_id is None:
            raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
        try:
            _authorize_document_staging_identity(session, run.project_id, run.document_version_id)
        except AppError as exc:
            raise AppError("validation_run_not_found", "Validation run was not found", status_code=404) from exc
    elif run.run_scope != "project_chat":
        raise AppError("validation_run_not_found", "Validation run was not found", status_code=404)
    return run


def _active_version_ids(session: Session, project_id: UUID) -> set[UUID]:
    return {manifest.document_version_id for manifest in session.scalars(_active_retrieval_manifest_query(project_id).where(ActiveVersionManifest.index_ready.is_(True)))}


def _filter_graph_edges(edges: list[ProjectGraphEdge], nodes: dict[str, ProjectGraphNode]) -> list[ProjectGraphEdge]:
    return [edge for edge in edges if edge.source in nodes and edge.target in nodes]


def _project_graph_without_chunk_content(
    session: Session,
    project: Project,
    version_ids: set[UUID],
    node_limit: int,
    *,
    allow_preview: bool = False,
) -> ProjectGraphResponse:
    return _read_neo4j_project_graph(project, version_ids, node_limit, session=session, allow_preview=allow_preview)


def _hydrate_graph_chunk_content(
    session: Session,
    graph: ProjectGraphResponse,
    project_id: UUID,
    version_ids: set[UUID],
) -> ProjectGraphResponse:
    eligible_ids: set[UUID] = set()
    expected_versions: dict[UUID, UUID] = {}
    for node in graph.nodes:
        if node.type != "Chunk":
            continue
        chunk_id = _uuid_or_none(node.id)
        raw_version_id = node.metadata.get("document_version_id")
        version_id = _uuid_or_none(str(raw_version_id)) if raw_version_id is not None else None
        if chunk_id is None or version_id not in version_ids:
            continue
        eligible_ids.add(chunk_id)
        expected_versions[chunk_id] = version_id

    hydrated: dict[UUID, tuple[UUID, int, str, str | None, str]] = {}
    if eligible_ids and version_ids:
        rows = session.execute(
            select(
                Chunk.id,
                Chunk.document_version_id,
                Chunk.chunk_index,
                Chunk.content,
                Chunk.markdown_content,
                Chunk.display_markdown,
            ).where(
                Chunk.id.in_(eligible_ids),
                Chunk.project_id == project_id,
                Chunk.document_version_id.in_(version_ids),
                Chunk.status == "active",
            )
        )
        for chunk_id, version_id, chunk_index, content, markdown_content, display_markdown in rows:
            if expected_versions.get(chunk_id) != version_id:
                continue
            authorized_display = next(
                (
                    value
                    for value in (display_markdown, markdown_content, content)
                    if isinstance(value, str) and value.strip()
                ),
                "",
            )
            hydrated[chunk_id] = (version_id, int(chunk_index), content, markdown_content, authorized_display)

    nodes: list[ProjectGraphNode] = []
    for node in graph.nodes:
        if node.type != "Chunk":
            nodes.append(node)
            continue
        metadata = {
            key: value
            for key, value in node.metadata.items()
            if key not in {"chunk_index", "content", "markdown_content", "display_markdown", "retrieval_text"}
        }
        chunk_id = _uuid_or_none(node.id)
        row = hydrated.get(chunk_id) if chunk_id is not None else None
        if row is not None:
            version_id, chunk_index, content, markdown_content, display_markdown = row
            metadata.update(
                {
                    "document_version_id": str(version_id),
                    "chunk_index": chunk_index,
                    "content": content,
                    "markdown_content": markdown_content,
                    "display_markdown": display_markdown,
                }
            )
        nodes.append(ProjectGraphNode(id=node.id, type=node.type, label=node.label, metadata=metadata))
    graph.nodes = nodes
    return graph


def _neighbor_graph(graph: ProjectGraphResponse, node_id: str, node_limit: int) -> ProjectGraphResponse:
    node_by_id = {node.id: node for node in graph.nodes}
    selected_node = node_by_id.get(node_id)
    if selected_node is None:
        return ProjectGraphResponse(project_id=graph.project_id, nodes=[], edges=[], truncated=graph.truncated, node_limit=node_limit)

    neighbor_ids = {node_id}
    selected_edges: list[ProjectGraphEdge] = []
    for edge in graph.edges:
        if edge.source == node_id or edge.target == node_id:
            neighbor_ids.add(edge.source)
            neighbor_ids.add(edge.target)
            selected_edges.append(edge)

    ordered_nodes = [selected_node] + [node for node in graph.nodes if node.id in neighbor_ids and node.id != node_id]
    truncated = graph.truncated or len(ordered_nodes) > node_limit
    limited_nodes = ordered_nodes[:node_limit]
    limited_node_map = {node.id: node for node in limited_nodes}
    return ProjectGraphResponse(
        project_id=graph.project_id,
        nodes=limited_nodes,
        edges=_filter_graph_edges(selected_edges, limited_node_map),
        truncated=truncated,
        node_limit=node_limit,
    )


def _read_neo4j_project_graph(project: Project, active_version_ids: set[UUID], node_limit: int = 120,
                              *, session: Session, allow_preview: bool = False) -> ProjectGraphResponse:
    from neo4j.exceptions import Neo4jError, ServiceUnavailable, SessionExpired
    from app.core.config import get_settings
    from app.domain.graph_projection import build_graph_projection
    from app.domain.graph_reconciliation import VERIFIED_GRAPHS, Neo4jProjectionStore

    nodes: dict[str, ProjectGraphNode] = {}
    edges: dict[str, ProjectGraphEdge] = {}
    store = Neo4jProjectionStore(get_settings())
    for version_id in sorted(active_version_ids, key=str):
        version = session.get(DocumentVersion, version_id)
        document = session.get(Document, version.document_id) if version else None
        if version is None or document is None or version.project_id != project.id or document.project_id != project.id or document.is_deleted:
            raise AppError("document_version_not_found", "Document version was not found in the authorized scope", status_code=404)
        projection = build_graph_projection(session, project, document, version)
        if allow_preview and version.published_at is None:
            graph = projection.graph
        elif version.published_at is not None and VERIFIED_GRAPHS.fresh(projection):
            # CHG-526 GRAPHVERIFY526-001: matched Neo4j within the last 60 seconds; a match means the graphs are equal.
            graph = projection.graph
        else:
            try:
                actual = store.read(projection, source_session=session)  # CHG-525 GRAPHPERF525-001: the request's connection
            except (Neo4jError, ServiceUnavailable, SessionExpired, OSError) as exc:
                raise AppError("graph_projection_not_ready", "Graph projection is not ready", status_code=503) from exc
            if version.published_at is None or not actual.matches(projection):
                raise AppError("graph_projection_not_ready", "Graph projection is not ready", status_code=503)
            VERIFIED_GRAPHS.remember(projection)
            graph = actual.graph
        ids = {node["id"]: f'tag:{node["id"]}' if node["type"] == "Tag" else node["id"] for node in graph["nodes"]}
        for node in graph["nodes"]:
            props = node["properties"]
            key = ids[node["id"]]
            metadata = {**props, "technical_id": node["id"]}
            if node["type"] == "Project":
                metadata["status"] = project.status
            elif node["type"] == "DocumentVersion":
                metadata["status"] = version.status
            elif node["type"] == "Document":
                previous_ids = nodes[key].metadata.get("document_version_ids", []) if key in nodes else []
                metadata.update(version_label=version.version_label, version_status=version.status,
                    document_version_ids=[*previous_ids, str(version.id)])
            nodes[key] = ProjectGraphNode(id=key, type=node["type"],
                label=props.get("name") or props.get("title") or props.get("version_label") or node["type"],
                metadata=metadata)
        for edge in graph["edges"]:
            source, target = ids[edge["source"]], ids[edge["target"]]
            key = f'{source}:{target}:{edge["type"]}'
            edges[key] = ProjectGraphEdge(id=key, source=source, target=target, type=edge["type"], metadata=edge["properties"])
    # CHG-442 REF442-007: reference lines. Unpublished previews link chunks to the documents they cite; published
    # documents show the document-to-document REFERENCES relation kept in PostgreSQL and the formal graph.
    from app.domain.graph_references import preview_reference_lines, published_reference_edges
    preview_ids = [version_id for version_id in active_version_ids if allow_preview and (v := session.get(DocumentVersion, version_id)) is not None and v.published_at is None]
    from app.domain.graph_references import RELATION_LABELS
    for chunk_id, target_id, title, relation in preview_reference_lines(session, preview_ids):
        if chunk_id not in nodes:
            continue
        if target_id not in nodes:
            nodes[target_id] = ProjectGraphNode(id=target_id, type="Document", label=title, metadata={"technical_id": target_id, "reference_target": True})
        label = RELATION_LABELS[relation]
        key = f"{chunk_id}:{target_id}:{label}"
        edges[key] = ProjectGraphEdge(id=key, source=chunk_id, target=target_id, type=label, metadata={})
    for relation, label in RELATION_LABELS.items():
        for (source_id, target_id), meta in published_reference_edges(session, project.id, relation).items():
            if source_id in nodes and target_id in nodes:
                key = f"{source_id}:{target_id}:{label}"
                edges[key] = ProjectGraphEdge(id=key, source=source_id, target=target_id, type=label, metadata={"count": meta["count"]})
    priority = {"Project": 0, "Document": 1, "DocumentVersion": 2, "Chunk": 3, "Tag": 4}
    ordered = sorted(nodes.values(), key=lambda n: (priority[n.type], n.metadata.get("chunk_index", 0), n.id))
    visible = {n.id: n for n in ordered[:node_limit]}
    type_counts: dict[str, int] = {}
    for node in nodes.values():
        type_counts[node.type] = type_counts.get(node.type, 0) + 1
    # CHG-495 UIRD-API-005: totals of the whole graph before node_limit applies.
    return ProjectGraphResponse(project_id=project.id, nodes=list(visible.values()),
        edges=_filter_graph_edges(list(edges.values()), visible), truncated=len(nodes) > node_limit, node_limit=node_limit,
        total_node_count=len(nodes), total_edge_count=len(_filter_graph_edges(list(edges.values()), nodes)),
        node_type_counts=type_counts)
