"""Project retrieval and answer generation shared by Chat and validation runs (OPT424-021).

Moved unchanged from app.api.routes.serving so domain code and workers never import route modules:
retrieval scope resolution, staging/published hybrid search, prompt chunk selection and the
citation-bound answer call.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass
from concurrent.futures import Future, ThreadPoolExecutor
import urllib.error

from app.api.schemas import ProjectChatCitation
from app.core.errors import AppError, error_code
from app.db.models import AIModel, ActiveVersionManifest, Chunk, ChunkReference, Document, DocumentVersion, EmbeddingProfile, Project
from app.db.session import release_connection
from app.domain.ai_provider import generate_rag_answer
from app.domain.chat_citations import attach_document_titles, chunk_display_markdown
from app.domain.chat_retrieval import fuse_ranked_hits, is_markdown_heading_only, is_structural_only
from app.domain.chunk_artifacts import chunk_artifacts_verified, require_ready_chunk_artifacts
from app.domain.embeddings import embed_queries, embed_query
from app.domain.extraction_pipeline import staging_index_name
from app.domain.retrieval_tuning import RetrievalTuning, as_tuning, rerank_select
from app.domain import index_layout
from app.domain.staging_retention import require_unexpired
from app.domain.system_prompts import resolve_system_prompt
from app.integrations import opensearch_client
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, defer
from uuid import UUID

logger = logging.getLogger("nomosmart.retrieval")
# CHG-486 TOPKP486-004 replaces the fixed 2 chunks per sub-question (CHG-450 D450-03): sub-questions inherit K and P.


def _resolve_retrieval_scope(session: Session, project_id: UUID, document_version_ids: list[UUID] | None) -> tuple[list[ActiveVersionManifest], set[UUID], set[UUID]]:
    manifests = list(session.scalars(_active_retrieval_manifest_query(project_id).where(ActiveVersionManifest.index_ready.is_(True))))
    if not manifests:
        raise AppError("active_manifest_required", "Project has no ready active manifest for retrieval", status_code=409)
    manifest_ids = {manifest.document_version_id for manifest in manifests}
    requested_ids = set(document_version_ids or manifest_ids)
    if not requested_ids or not requested_ids.issubset(manifest_ids):
        raise AppError("retrieval_scope_denied", "Retrieval scope must be active published document versions in this project", status_code=403)
    return manifests, manifest_ids, requested_ids


SELECTED_SCOPE_MAX = 1  # CHG-624 LVLSCOPE624-001: a question asks the whole project or one document


def check_selected_scope_size(document_version_ids) -> None:
    """CHG-624 LVLSCOPE624-001: the scope comes from the level asked at, never from a choice of several documents."""
    if len(set(document_version_ids or [])) > SELECTED_SCOPE_MAX:
        raise AppError("retrieval_scope_too_large", "A question searches the whole project or exactly one document version",
                       status_code=422, details={"max": SELECTED_SCOPE_MAX})


@dataclass(frozen=True)
class RetrievalScope:
    """The scope of one question (CHG-621 SCOPEALL621-001).

    `search_ids` is what the question searches: every ready live version for the whole-project scope, otherwise the
    named versions. What is stored and compared is `ids`: empty for the whole project (D621-02), so neither the
    request, the record nor the response lists every document.
    """

    all_documents: bool
    search_ids: set[UUID]

    @property
    def ids(self) -> set[UUID]:
        return set() if self.all_documents else set(self.search_ids)

    @property
    def stored(self) -> list[str]:
        return [str(item) for item in sorted(self.ids, key=str)]

    @property
    def document_version_id(self) -> UUID | None:
        return next(iter(self.ids)) if len(self.ids) == 1 else None

    @property
    def document_scope(self) -> str:
        return "all" if self.all_documents else "selected"


def resolve_question_scope(session: Session, project_id: UUID, scope_mode: str, document_version_ids) -> RetrievalScope:
    """Published questions without versions search every ready live document; staging needs exactly its versions."""
    check_selected_scope_size(document_version_ids)
    if scope_mode == "document_staging":
        return RetrievalScope(False, _resolve_document_staging_scope(session, project_id, document_version_ids))
    _manifests, _manifest_ids, requested = _resolve_retrieval_scope(session, project_id, document_version_ids)
    return RetrievalScope(not document_version_ids, requested)


def document_scope_of(scope_mode: str | None, stored_ids) -> str:
    """CHG-621 SCOPEALL621-002: a published record or run that stores no versions asked the whole project."""
    return "all" if scope_mode in {"published", "project_chat"} and not stored_ids else "selected"


def _active_retrieval_manifest_query(project_id: UUID):
    return (
        select(ActiveVersionManifest)
        .join(Document, ActiveVersionManifest.document_id == Document.id)
        .join(DocumentVersion, ActiveVersionManifest.document_version_id == DocumentVersion.id)
        .where(
            ActiveVersionManifest.project_id == project_id,
            Document.project_id == project_id,
            DocumentVersion.project_id == project_id,
            DocumentVersion.document_id == Document.id,
            Document.is_deleted.is_(False),
            Document.status == "active",
            DocumentVersion.status == "active",
        )
    )


def _resolve_document_staging_scope(session: Session, project_id: UUID, document_version_ids: list[UUID] | None) -> set[UUID]:
    requested_ids = set(document_version_ids or [])
    if not requested_ids:
        raise AppError("retrieval_scope_required", "Document staging retrieval requires an explicit document version scope", status_code=422)
    # Parent locks must precede the shared Version fence. Otherwise evidence's
    # parent FKs can wait on a writer that is itself waiting for this Version.
    # KEY SHARE parents allow concurrent readers; Version SHARE protects JSON
    # citations through evidence commit. Lock multi-document scopes in ID order.
    project = session.scalar(select(Project).where(Project.id == project_id)
        .with_for_update(read=True, key_share=True).execution_options(populate_existing=True))
    if project is None or project.status != "active":
        raise AppError("project_archived", "Archived projects cannot serve staging retrieval", status_code=409)
    scope = list(session.execute(select(DocumentVersion.id, DocumentVersion.document_id, DocumentVersion.project_id)
        .where(DocumentVersion.id.in_(requested_ids))))
    if {row.id for row in scope} != requested_ids or any(row.project_id != project_id for row in scope):
        raise AppError("retrieval_scope_denied", "Retrieval scope must be document versions in this project", status_code=403)
    document_ids = {row.document_id for row in scope}
    documents = list(session.scalars(select(Document).where(Document.id.in_(document_ids))
        .order_by(Document.id).with_for_update(read=True, key_share=True).execution_options(populate_existing=True)))
    versions = list(session.scalars(select(DocumentVersion).where(DocumentVersion.id.in_(requested_ids))
        .order_by(DocumentVersion.id).with_for_update(read=True).execution_options(populate_existing=True)))
    if {version.id for version in versions} != requested_ids or any(version.project_id != project_id for version in versions):
        raise AppError("retrieval_scope_denied", "Retrieval scope must be document versions in this project", status_code=403)
    if {document.id for document in documents} != {version.document_id for version in versions} or any(document.project_id != project_id or document.is_deleted or document.status == "deleted" for document in documents):
        raise AppError("retrieval_scope_denied", "Retrieval scope must be non-deleted documents in this project", status_code=403)
    for version in versions:
        require_unexpired(session, version.id)
        require_ready_chunk_artifacts(session, version)
    return requested_ids


def _select_chat_model(session: Session, project: Project) -> AIModel:
    model = session.get(AIModel, project.llm_model_id) if project.llm_model_id else None
    if model is None or model.deleted_at is not None:
        model = session.scalar(select(AIModel).where(AIModel.model_type == "Chat", AIModel.is_active.is_(True), AIModel.is_default.is_(True), AIModel.deleted_at.is_(None)))
    if model is None or not model.is_active or model.deleted_at is not None:
        raise AppError("model_configuration_required", "An active Chat Model is required to generate an answer", status_code=409)
    if model.provider.lower() not in {"ollama", "vllm"} and not model.api_key_configured:
        raise AppError("model_configuration_required", "Chat Model credential is required to generate an answer", status_code=409)
    return model


def _generate_citation_bound_answer(session: Session, question: str, citations: list[ProjectChatCitation], model: AIModel | None, history: list[tuple[str, str]] | None = None, *, project_id: UUID | None = None):
    # CHG-510 PRMT510-003: the project's own Chat prompt layer applies to its answers.
    system_prompt = resolve_system_prompt(session, model=model, model_type="Chat", project_id=project_id) if model is not None else None
    release_connection(session)  # CHG-606 ASKDB606-001: no database connection while the provider answers
    return generate_rag_answer(question=question, citations=citations, model=model, system_prompt=system_prompt, history=history)


def _search_document_staging_chunks(session: Session, project_id: UUID, version_ids: set[UUID], question: str, top_k: "RetrievalTuning | int", *, source_channel: str = "chat_test", actor_user_id: UUID | None = None) -> list[ProjectChatCitation]:
    for version_id in version_ids:
        require_unexpired(session, version_id)
    return _search_hybrid_chunks(session, project_id, version_ids, question, top_k, scope="staging", source_channel=source_channel, actor_user_id=actor_user_id)


def _search_published_chunks(session: Session, project_id: UUID, version_ids: set[UUID], question: str, top_k: "RetrievalTuning | int", *, source_channel: str = "chat_test", actor_user_id: UUID | None = None) -> list[ProjectChatCitation]:
    # CHG-602 SCOPE602-002: a scope that is every live version of the project is searched by project, not by listing them.
    live_count = session.scalar(select(func.count()).select_from(_live_version_ids(project_id).subquery()))
    whole_project = bool(version_ids) and len(version_ids) == live_count
    return _search_hybrid_chunks(session, project_id, version_ids, question, top_k, scope="published", source_channel=source_channel,
                                 actor_user_id=actor_user_id, whole_project=whole_project)


def _live_version_ids(project_id: UUID):
    """The version ids of every live (searchable) document of the project, as a subquery (CHG-602 SCOPE602-002)."""
    return (_active_retrieval_manifest_query(project_id).where(ActiveVersionManifest.index_ready.is_(True))
            .with_only_columns(ActiveVersionManifest.document_version_id))


def _version_scope(column, project_id: UUID, version_ids, whole_project: bool):
    """SQL condition limiting `column` to the scope: a join on the live versions, or the selected list."""
    return column.in_(_live_version_ids(project_id)) if whole_project else column.in_(list(version_ids))


def _search_hybrid_chunks(session: Session, project_id: UUID, version_ids: set[UUID], question: str, top_k: "RetrievalTuning | int", *, scope: str, source_channel: str, actor_user_id: UUID | None, whole_project: bool = False) -> list[ProjectChatCitation]:
    # CHG-610 RBQA610-001 (D610-02): searching continues while the project's vectors are rebuilt; it reads the
    # version-to-build mapping, which the switch changes in one transaction.
    from app.core.config import get_settings

    tuning = as_tuning(top_k)
    top_k = tuning.top_k
    whole_project = whole_project and scope == "published"
    statement = select(DocumentVersion).where(_version_scope(DocumentVersion.id, project_id, version_ids, whole_project))
    if scope == "published":
        # CHG-575 PERF575-007: published search never reads chunk_strategy (staging may build its index from it).
        statement = statement.options(defer(DocumentVersion.chunk_strategy))
    versions = list(session.scalars(statement))
    if {version.id for version in versions} != version_ids or any(version.project_id != project_id for version in versions):
        raise AppError("retrieval_scope_inconsistent", "Retrieval versions are inconsistent with project scope", status_code=409)
    # CHG-523 RETLOAD523-002: chunks are read for the hits that need them, not the whole scope up front.
    chunks_by_id = _ScopedChunks(session, project_id, version_ids, whole_project=whole_project)
    if not chunks_by_id.exist():
        return []
    chunks_by_position = chunks_by_id.positions
    settings = get_settings()
    if scope == "staging":
        _ensure_document_staging_indices(session, project_id, versions, chunks_by_id, settings)
    profile_versions: dict[UUID, list[DocumentVersion]] = {}
    for version in versions:
        if not version.embedding_profile_id:
            raise AppError("embedding_profile_required", "Embedding Profile is required before hybrid retrieval", status_code=409)
        profile_versions.setdefault(version.embedding_profile_id, []).append(version)
    qa = None
    classification: Future | None = None
    if scope == "published":
        from app.domain.system_parameter_store import question_answering_settings
        qa = question_answering_settings(session)  # CHG-445 ROUTE445-004: database-owned, read per question
        if qa["reference_routing_enabled"]:
            # 0 when sub-question splitting is turned off.
            max_sub = qa["subquestion_max"] if qa["subquestion_enabled"] else 0  # CHG-450 SUBQ450-004
            # CHG-578 PARALLEL578-001: classification needs only the question and titles, so it runs while the main search does.
            classification = _start_classification(session, project_id, versions, question, settings=settings, source_channel=source_channel,
                                                   actor_user_id=actor_user_id, max_sub_questions=max_sub, whole_project=whole_project)
    citations: list[ProjectChatCitation] = []
    query_targets: dict[UUID, tuple[str, list[float], int]] = {}
    # TOPKP486-002: with reranking, the whole candidate pool of every index is collected first and reranked once.
    pool: list[tuple[dict, Chunk, str]] = []
    pool_ids: set[UUID] = set()
    full = False
    for profile_id, scoped_versions in profile_versions.items():
        if full:
            break
        profile = session.get(EmbeddingProfile, profile_id)
        if profile is None:
            raise AppError("embedding_profile_required", "Embedding Profile is required before hybrid retrieval", status_code=409)
        index_scopes = _hybrid_index_scopes(settings.opensearch_index_prefix, project_id, scoped_versions, scope, profile=profile)
        with tuning.stage("query_embedding"):
            _model, query_vector = embed_query(session, profile=profile, question=question, settings=settings, project_id=project_id, actor_user_id=actor_user_id, source_channel=source_channel)
        for index_name, scoped_version_ids in index_scopes:
            for scoped_id in scoped_version_ids:
                query_targets[scoped_id] = (index_name, query_vector, profile.mapping_version)
            if full:
                continue
            with tuning.stage("search"):
                hits = _opensearch_hybrid_search(
                    index_name,
                    project_id,
                    question,
                    query_vector,
                    None if whole_project else [str(item) for item in scoped_version_ids],
                    top_k,
                    scope=scope,
                    mapping_version=profile.mapping_version,
                )
            if tuning.reranking:
                for hit, chunk in _select_prompt_chunks(hits, chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position,
                                                        project_id=project_id, scoped_version_ids=scoped_version_ids, limit=len(hits)):
                    if chunk.id not in pool_ids:
                        pool.append((hit, chunk, index_name))
                        pool_ids.add(chunk.id)
                continue
            remaining = top_k - len(citations)
            selected_hits = _select_prompt_chunks(
                hits,
                chunks_by_id=chunks_by_id,
                chunks_by_position=chunks_by_position,
                project_id=project_id,
                scoped_version_ids=scoped_version_ids,
                limit=remaining,
            )
            for hit, chunk in selected_hits:
                citations.append(_hybrid_citation(chunk, hit, index_name))
                if len(citations) >= top_k:
                    full = True
                    break
    if pool:
        release_connection(session)  # CHG-606 ASKDB606-001: the rerank call waits without a connection
        chosen = rerank_select(tuning, question, pool, lambda item: _rerank_text(item[1]), step="main")
        if chosen is None:  # RERANK486-005: rerank failed; keep the RRF order of the pool
            chosen = pool[:top_k]
        citations = [_hybrid_citation(chunk, hit, index_name) for hit, chunk, index_name in chosen]
        tuning.record_step("main", candidates=len(pool), selected=len(citations))
    else:
        tuning.record_step("main", candidates=len(citations), selected=len(citations))
    if scope == "published" and qa is not None:
        if qa["reference_routing_enabled"]:
            release_connection(session)  # CHG-606 ASKDB606-001: wait for the classification without a connection
            with tuning.stage("classification"):  # the wait for the classification started before the search
                decision = classification.result() if classification is not None else None
            if decision is not None:
                with tuning.stage("reference_routing"):
                    citations.extend(_route_reference_question(session, project_id, versions, citations, question, query_targets, decision,
                                                               whole_project=whole_project,
                                                               chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position,
                                                               limit=qa["reference_routing_max_documents"]))
                with tuning.stage("subquestions"):
                    citations.extend(_search_sub_questions(session, project_id, profile_versions, citations, decision.sub_questions,
                                                           chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position, settings=settings,
                                                           source_channel=source_channel, actor_user_id=actor_user_id, tuning=tuning,
                                                           whole_project=whole_project))
        with tuning.stage("reference_expansion"):
            citations.extend(_expand_along_references(session, project_id, versions, citations, question, query_targets,
                                                      whole_project=whole_project,
                                                      chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position, settings=settings,
                                                      enabled=qa["reference_expansion_enabled"], limit=qa["reference_expansion_max_chunks"],
                                                      tuning=tuning))
        _mark_superseded(session, project_id, citations)
    attach_document_titles(session, project_id, citations)
    tuning.trace["citations"] = len(citations)
    return citations


class _ScopedChunks:
    """CHG-523 RETLOAD523-002, D523-02: active chunks of an authorized retrieval scope, read when a hit needs them.

    `get(chunk_id)` and `positions.get((document_id, version_id, chunk_index))` answer like the former dictionaries of
    every active chunk in the scope; each batch of hits is read with one query (`prefetch`) and kept for the question.
    """

    def __init__(self, session: Session, project_id: UUID, version_ids: set[UUID], *, whole_project: bool = False) -> None:
        self._session = session
        self._scope = (Chunk.project_id == project_id, _version_scope(Chunk.document_version_id, project_id, version_ids, whole_project),
                       Chunk.status == "active")
        self._by_id: dict[UUID, Chunk | None] = {}
        self._by_position: dict[tuple[UUID, UUID, int], Chunk | None] = {}
        self.positions = _ScopedChunkPositions(self)

    def exist(self) -> bool:
        return self._session.scalar(select(Chunk.id).where(*self._scope).limit(1)) is not None

    def prefetch(self, chunk_ids) -> None:
        missing = {chunk_id for chunk_id in chunk_ids if chunk_id not in self._by_id}
        if not missing:
            return
        for chunk in self._session.scalars(select(Chunk).where(*self._scope, Chunk.id.in_(missing))):
            self._remember(chunk)
        for chunk_id in missing:
            self._by_id.setdefault(chunk_id, None)

    def get(self, chunk_id: UUID) -> Chunk | None:
        self.prefetch((chunk_id,))
        return self._by_id.get(chunk_id)

    def at(self, position: tuple[UUID, UUID, int]) -> Chunk | None:
        if position not in self._by_position:
            document_id, version_id, chunk_index = position
            chunk = self._session.scalar(select(Chunk).where(
                *self._scope, Chunk.document_id == document_id, Chunk.document_version_id == version_id,
                Chunk.chunk_index == chunk_index).order_by(Chunk.created_at, Chunk.id).limit(1))
            if chunk is not None:
                self._remember(chunk)
            self._by_position.setdefault(position, chunk)
        return self._by_position[position]

    def _remember(self, chunk: Chunk) -> None:
        self._by_id[chunk.id] = chunk
        self._by_position.setdefault((chunk.document_id, chunk.document_version_id, chunk.chunk_index), chunk)


class _ScopedChunkPositions:
    def __init__(self, chunks: _ScopedChunks) -> None:
        self._chunks = chunks

    def get(self, position: tuple[UUID, UUID, int]) -> Chunk | None:
        return self._chunks.at(position)


def _prefetch_hit_chunks(chunks_by_id, chunk_ids) -> None:
    prefetch = getattr(chunks_by_id, "prefetch", None)
    if prefetch is not None:
        prefetch(chunk_ids)


def _hit_chunk_id(hit: dict) -> UUID | None:
    try:
        return UUID(hit.get("_source", {})["chunk_id"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _rerank_text(chunk: Chunk) -> str:
    """Text a rerank model scores: the section path (when any) and the chunk content."""
    heading = " > ".join(str(item).strip() for item in (chunk.heading_path or []) if str(item).strip())
    content = chunk.content or ""
    return f"{heading}\n{content}" if heading else content


# CHG-578 PARALLEL578-001 (D578-05): classification runs on a small shared pool while the main search runs.
_CLASSIFICATION_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="question-routing")


def _start_classification(session: Session, project_id: UUID, versions: list[DocumentVersion], question: str, *, settings,
                          source_channel: str, actor_user_id: UUID | None, max_sub_questions: int,
                          whole_project: bool = False) -> Future | None:
    """CHG-445 ROUTE445-001 / CHG-450 SUBQ450-001: one Chat model call decides the reference intent and the sub-questions.
    The database reads happen here; the thread only calls the model and records usage on its own connection.
    Returns None when the project has no usable Chat model.

    CHG-613 TITLEROUTE613-001: a scope of more than MAX_TITLES documents takes its titles from the document-title index
    (in the thread) plus the queued documents of the scope (read here), instead of loading every title."""
    from app.domain.question_routing import MAX_TITLES, classify_question
    project = session.get(Project, project_id)
    model = session.get(AIModel, project.llm_model_id) if project is not None and project.llm_model_id else None
    if model is None or model.deleted_at is not None or model.model_type != "Chat":
        return None
    detached = AIModel(**{column.key: getattr(model, column.key) for column in AIModel.__table__.columns})
    version_by_document = {version.document_id: version for version in versions}
    common = {"model": detached, "question": question, "settings": settings, "source_channel": source_channel, "project_id": project_id,
              "actor_user_id": actor_user_id, "max_sub_questions": max_sub_questions}
    if len(version_by_document) > MAX_TITLES:
        from app.domain.document_titles import queued_titles

        scope = set(version_by_document)
        queued = {document_id: title for document_id, title in queued_titles(session, project_id).items() if document_id in scope}
        return _CLASSIFICATION_POOL.submit(_classify_from_title_index, scope=scope, queued=queued, whole_project=whole_project, **common)
    titles = {title: document_id for document_id, title in session.execute(
        select(Document.id, Document.title).where(Document.id.in_(list(version_by_document)), Document.is_deleted.is_(False)))}
    return _CLASSIFICATION_POOL.submit(classify_question, documents=titles, **common)


def _classify_from_title_index(*, scope: set[UUID], queued: dict[UUID, str], whole_project: bool, question: str, settings, **common):
    """TITLEROUTE613-001: classify with the routing titles of a large scope; an index that cannot be queried fails this routing."""
    from app.domain.question_routing import RoutingDecision, classify_question

    try:
        titles = _routing_titles(settings, common["project_id"], question, scope=scope, queued=queued, whole_project=whole_project)
    except AppError:
        logger.warning("question_routing_title_index_unavailable", extra={"project_id": str(common["project_id"])})
        return RoutingDecision(status="failed")
    return classify_question(documents=titles, question=question, settings=settings, **common)


def _routing_titles(settings, project_id: UUID, question: str, *, scope: set[UUID], queued: dict[UUID, str],
                    whole_project: bool) -> dict[str, UUID]:
    """Quoted names first, then the most similar titles, up to MAX_TITLES documents of the scope (title -> document).

    Queued documents (not in the index yet, D613-02) are added with their current title: those whose name is quoted
    with the quoted ones, the others after the index results. AppError when the index cannot be queried."""
    from app.domain.chunk_references import reference_key
    from app.domain.document_titles import quoted_keys, shortlist
    from app.domain.question_routing import MAX_TITLES

    hits = shortlist(settings, project_id, question, MAX_TITLES, scope_document_ids=None if whole_project else scope)
    keys = set(quoted_keys(question))
    quoted_queued = [(document_id, title, True) for document_id, title in queued.items() if reference_key(title) in keys]
    chars = set(question)
    other_queued = sorted(((document_id, title, False) for document_id, title in queued.items() if reference_key(title) not in keys),
                          key=lambda item: (-len(chars.intersection(item[1])), item[1]))
    ordered = [hit for hit in hits if hit[2]] + quoted_queued + [hit for hit in hits if not hit[2]] + other_queued
    picked: dict[UUID, str] = {}
    for document_id, title, _quoted in ordered:
        if len(picked) >= MAX_TITLES:
            break
        if document_id in scope and document_id not in picked:
            picked[document_id] = queued.get(document_id, title)
    return {title: document_id for document_id, title in picked.items() if title}


def _search_sub_questions(session: Session, project_id: UUID, profile_versions: dict[UUID, list[DocumentVersion]],
                          citations: list[ProjectChatCitation], sub_questions: list[str], *, chunks_by_id: dict, chunks_by_position: dict,
                          settings, source_channel: str, actor_user_id: UUID | None, tuning: RetrievalTuning,
                          whole_project: bool = False) -> list[ProjectChatCitation]:
    """CHG-450 SUBQ450-002/003, CHG-486 TOPKP486-004: each sub-question gets its own query vector and hybrid search over
    the same authorized published scope and inherits K and P: up to K chunks not cited yet (RRF order), or with
    reranking the chunks its own rerank keeps. A failing sub-question is skipped."""
    limit = tuning.top_k
    taken = {citation.chunk_id for citation in citations}
    added: list[ProjectChatCitation] = []
    if not sub_questions:
        return added
    # CHG-578 PARALLEL578-001: every sub-question's vector for one profile comes from one Embedding request.
    vectors: dict[UUID, tuple[EmbeddingProfile, list[list[float]]]] = {}
    try:
        for profile_id in profile_versions:
            profile = session.get(EmbeddingProfile, profile_id)
            if profile is not None:
                vectors[profile_id] = (profile, embed_queries(session, profile=profile, questions=list(sub_questions), settings=settings,
                                                              project_id=project_id, actor_user_id=actor_user_id,
                                                              source_channel=source_channel)[1])
    except Exception as exc:  # noqa: BLE001 - SUBQ450-003: sub-questions never fail the answer
        logger.warning("subquestion_search_failed", extra={"project_id": str(project_id), "error_code": error_code(exc, type(exc).__name__)})
        return added
    for number, sub_question in enumerate(sub_questions, start=1):
        pool: list[tuple[dict, Chunk, str]] = []
        try:
            for profile_id, scoped_versions in profile_versions.items():
                if len(pool) >= limit and not tuning.reranking:
                    break
                if profile_id not in vectors:
                    continue
                profile, profile_vectors = vectors[profile_id]
                vector = profile_vectors[number - 1]
                for index_name, scoped_version_ids in _hybrid_index_scopes(settings.opensearch_index_prefix, project_id, scoped_versions, "published", profile=profile):
                    if len(pool) >= limit and not tuning.reranking:
                        break
                    hits = _opensearch_hybrid_search(index_name, project_id, sub_question, vector,
                                                     None if whole_project else [str(item) for item in scoped_version_ids],
                                                     limit + len(taken), scope="published", mapping_version=profile.mapping_version)
                    for hit, chunk in _select_prompt_chunks(hits, chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position,
                                                            project_id=project_id, scoped_version_ids=scoped_version_ids,
                                                            limit=len(hits) if tuning.reranking else limit + len(taken)):
                        if chunk.id in taken or any(chunk.id == item[1].id for item in pool):
                            continue
                        pool.append((hit, chunk, index_name))
                        if len(pool) >= limit and not tuning.reranking:
                            break
            release_connection(session)  # CHG-606 ASKDB606-001
            chosen = rerank_select(tuning, sub_question, pool, lambda item: _rerank_text(item[1]), step=f"subquestion_{number}")
            if chosen is None:
                chosen = pool[:limit]
            for hit, chunk, index_name in chosen:
                added.append(_hybrid_citation(chunk, hit, index_name, via_subquestion=True))
                taken.add(chunk.id)
            tuning.record_step(f"subquestion_{number}", candidates=len(pool), selected=len(chosen))
        except Exception as exc:  # noqa: BLE001 - SUBQ450-003: one sub-question never fails the answer
            logger.warning("subquestion_search_failed", extra={"project_id": str(project_id), "error_code": error_code(exc, type(exc).__name__)})
    return added


def _route_reference_question(session: Session, project_id: UUID, versions: list[DocumentVersion], citations: list[ProjectChatCitation],
                              question: str, query_targets: dict[UUID, tuple[str, list[float], int]], decision, *, chunks_by_id: dict,
                              chunks_by_position: dict, limit: int, whole_project: bool = False) -> list[ProjectChatCitation]:
    """CHG-445 ROUTE445-001/002: a reference question gets the named document and the documents linked to it.

    Linked documents come from resolved references inside this authorized published scope, ordered by reference
    count; the named documents come first; at most `limit` documents in all. Each document is searched once more with
    the same question and query vector (no new embedding) and contributes its best chunk, marked `via_reference`.
    """
    version_by_document = {version.document_id: version for version in versions}
    if decision.intent == "none":
        return []
    if decision.intent in ("supersedes", "superseded_by"):
        return _route_supersede_question(session, project_id, versions, citations, question, query_targets, decision,
                                         chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position, limit=limit,
                                         whole_project=whole_project)
    named = set(decision.document_ids)
    column, other = ((ChunkReference.target_document_id, ChunkReference.document_id) if decision.intent == "referenced_by"
                     else (ChunkReference.document_id, ChunkReference.target_document_id))
    linked: Counter[UUID] = Counter(session.scalars(
        select(other).join(Chunk, Chunk.id == ChunkReference.chunk_id)
        .where(ChunkReference.project_id == project_id, ChunkReference.status == "resolved", ChunkReference.is_deleted.is_(False),
               ChunkReference.relation_type == "references",
               Chunk.status == "active", _version_scope(ChunkReference.document_version_id, project_id, [version.id for version in versions], whole_project),
               column.in_(named))))
    ordered = list(decision.document_ids) + [doc for doc, _count in sorted(linked.items(), key=lambda item: (-item[1], str(item[0])))
                                             if doc not in named and doc in version_by_document]
    found = {citation.document_id for citation in citations}
    added: list[ProjectChatCitation] = []
    for document_id in ordered[:limit]:
        if document_id in found:
            continue
        version = version_by_document[document_id]
        target = query_targets.get(version.id)
        if target is None:
            continue
        index_name, query_vector, mapping_version = target
        hits = _opensearch_hybrid_search(index_name, project_id, question, query_vector, [str(version.id)], 3,
                                         scope="published", mapping_version=mapping_version)
        for hit, chunk in _select_prompt_chunks(hits, chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position,
                                                project_id=project_id, scoped_version_ids={version.id}, limit=1):
            added.append(_hybrid_citation(chunk, hit, index_name, via_reference=True))
            found.add(document_id)
    return added


def _hybrid_citation(chunk: Chunk, hit: dict, index_name: str, *, via_reference: bool = False, via_subquestion: bool = False) -> ProjectChatCitation:
    return ProjectChatCitation(
        document_id=chunk.document_id,
        document_version_id=chunk.document_version_id,
        chunk_id=chunk.id,
        chunk_index=chunk.chunk_index,
        title=chunk.title,
        score=hit.get("_score"),
        excerpt=_safe_excerpt(chunk.content),
        content_type=chunk.content_type,
        heading_path=list(chunk.heading_path or []),
        page=chunk.page_start or _first_source_page(chunk.source_mapping),
        source_mapping=chunk.source_mapping,
        index_name=index_name,
        display_markdown=chunk_display_markdown(chunk),
        generation_text=chunk.content,
        raw_markdown=chunk.markdown_content if (chunk.chunk_strategy or {}).get("source") == "structure_aware" else None,
        via_reference=via_reference,
        via_subquestion=via_subquestion,
    )


def _route_supersede_question(session: Session, project_id: UUID, versions: list[DocumentVersion], citations: list[ProjectChatCitation],
                              question: str, query_targets: dict[UUID, tuple[str, list[float], int]], decision, *, chunks_by_id: dict,
                              chunks_by_position: dict, limit: int, whole_project: bool = False) -> list[ProjectChatCitation]:
    """CHG-446 SUPER446-005: the chunk that states the supersede is the evidence, so it is added directly.

    `supersedes` X: the supersede chunks of X, then the superseded documents that are in scope (best chunk each).
    `superseded_by` Y: the supersede chunks that name Y, matched by target document or by normalized name when Y is
    not in the system. At most `limit` documents; all marked `via_reference`.
    """
    from app.domain.chunk_references import reference_key
    version_ids = [version.id for version in versions]
    version_by_document = {version.document_id: version for version in versions}
    rows = select(ChunkReference).join(Chunk, Chunk.id == ChunkReference.chunk_id).where(
        ChunkReference.project_id == project_id, ChunkReference.relation_type == "supersedes", ChunkReference.is_deleted.is_(False),
        Chunk.status == "active", _version_scope(ChunkReference.document_version_id, project_id, version_ids, whole_project))
    if decision.intent == "supersedes":
        rows = rows.where(ChunkReference.document_id.in_(decision.document_ids))
    else:
        keys = [reference_key(name) for name in decision.other_names]
        rows = rows.where(or_(ChunkReference.target_document_id.in_(decision.document_ids or [UUID(int=0)]),
                              ChunkReference.normalized_name.in_(keys or [""])))
    found_chunks = {citation.chunk_id for citation in citations}
    documents: list[UUID] = []
    added: list[ProjectChatCitation] = []
    targets: list[UUID] = []
    reference_rows = list(session.scalars(rows.order_by(ChunkReference.created_at)))
    _prefetch_hit_chunks(chunks_by_id, [row.chunk_id for row in reference_rows])
    for row in reference_rows:
        chunk = chunks_by_id.get(row.chunk_id)
        target = query_targets.get(row.document_version_id)
        if chunk is None or target is None:
            continue
        if row.document_id not in documents:
            if len(documents) >= limit:
                break
            documents.append(row.document_id)
        if chunk.id not in found_chunks:
            added.append(_hybrid_citation(chunk, {"_score": None}, target[0], via_reference=True))
            found_chunks.add(chunk.id)
        if decision.intent == "supersedes" and row.target_document_id in version_by_document:
            targets.append(row.target_document_id)
    for document_id in dict.fromkeys(targets):
        if len(documents) >= limit or document_id in documents:
            continue
        version = version_by_document[document_id]
        index_name, query_vector, mapping_version = query_targets.get(version.id, (None, None, None))
        if index_name is None:
            continue
        hits = _opensearch_hybrid_search(index_name, project_id, question, query_vector, [str(version.id)], 3,
                                         scope="published", mapping_version=mapping_version)
        for hit, chunk in _select_prompt_chunks(hits, chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position,
                                                project_id=project_id, scoped_version_ids={version.id}, limit=1):
            if chunk.id not in found_chunks:
                added.append(_hybrid_citation(chunk, hit, index_name, via_reference=True))
                found_chunks.add(chunk.id)
        documents.append(document_id)
    return added


def _mark_superseded(session: Session, project_id: UUID, citations: list[ProjectChatCitation]) -> None:
    """CHG-446 SUPER446-006: tell the model when a cited document has been superseded by a published document."""
    cited = {citation.document_id for citation in citations}
    if not cited:
        return
    newer: dict[UUID, list[str]] = {}
    for target, title in session.execute(
            select(ChunkReference.target_document_id, Document.title)
            .join(Chunk, Chunk.id == ChunkReference.chunk_id)
            .join(DocumentVersion, DocumentVersion.id == ChunkReference.document_version_id)
            .join(Document, Document.id == ChunkReference.document_id)
            .where(ChunkReference.project_id == project_id, ChunkReference.relation_type == "supersedes",
                   ChunkReference.status == "resolved", ChunkReference.is_deleted.is_(False), Chunk.status == "active",
                   DocumentVersion.status == "active", DocumentVersion.published_at.is_not(None), Document.is_deleted.is_(False),
                   ChunkReference.target_document_id.in_(cited))):
        if title not in newer.setdefault(target, []):
            newer[target].append(title)
    for citation in citations:
        titles = newer.get(citation.document_id)
        if titles and citation.generation_text and not citation.generation_text.startswith("（注意"):
            names = "、".join(f"〈{title}〉" for title in titles)
            citation.generation_text = f"（注意：本文件已被{names}取代，請優先採用新規定。）\n{citation.generation_text}"


def _expand_along_references(session: Session, project_id: UUID, versions: list[DocumentVersion], citations: list[ProjectChatCitation],
                             question: str, query_targets: dict[UUID, tuple[str, list[float], int]], *, chunks_by_id: dict,
                             chunks_by_position: dict, settings, enabled: bool, limit: int,
                             tuning: RetrievalTuning | None = None, whole_project: bool = False) -> list[ProjectChatCitation]:
    """CHG-442 REF442-006: one best chunk from each document linked to a retrieved one by a resolved reference.

    Depth 1, both directions, only documents already inside this authorized published scope, ordered by
    the number of references, at most `limit` extra chunks (system setting `reference_expansion_max_chunks`, CHG-445).
    CHG-486 TOPKP486-005: with reranking, the best chunks of up to 2 x `limit` linked documents are reranked against
    the question and kept by the same minimum score and P rule, still at most `limit`.
    """
    if not enabled or limit <= 0 or not citations:
        return []
    reranking = tuning is not None and tuning.reranking
    breadth = limit * 2 if reranking else limit
    version_by_document = {version.document_id: version for version in versions}
    found = {citation.document_id for citation in citations}
    linked: Counter[UUID] = Counter()
    for source, target in session.execute(
            select(ChunkReference.document_id, ChunkReference.target_document_id)
            .join(Chunk, Chunk.id == ChunkReference.chunk_id)
            .where(ChunkReference.project_id == project_id, ChunkReference.status == "resolved", ChunkReference.is_deleted.is_(False),
                   ChunkReference.relation_type == "references",
                   Chunk.status == "active",
                   _version_scope(ChunkReference.document_version_id, project_id, [version.id for version in versions], whole_project),
                   or_(ChunkReference.document_id.in_(found), ChunkReference.target_document_id.in_(found)))):
        other = target if source in found else source
        if other in version_by_document and other not in found:
            linked[other] += 1
    pool: list[tuple[dict, Chunk, str]] = []
    for document_id, _count in sorted(linked.items(), key=lambda item: (-item[1], str(item[0]))):
        if len(pool) >= breadth:
            break
        version = version_by_document[document_id]
        target = query_targets.get(version.id)
        if target is None:
            continue  # profile not embedded for this query; never embed again just to expand
        index_name, query_vector, mapping_version = target
        hits = _opensearch_hybrid_search(index_name, project_id, question, query_vector, [str(version.id)], 3,
                                         scope="published", mapping_version=mapping_version)
        for hit, chunk in _select_prompt_chunks(hits, chunks_by_id=chunks_by_id, chunks_by_position=chunks_by_position,
                                                project_id=project_id, scoped_version_ids={version.id}, limit=1):
            pool.append((hit, chunk, index_name))
    if reranking:
        release_connection(session)  # CHG-606 ASKDB606-001
    chosen = rerank_select(tuning, question, pool, lambda item: _rerank_text(item[1]), limit=limit, step="expansion") if reranking else None
    if chosen is None:
        chosen = pool[:limit]
    if tuning is not None:
        tuning.record_step("expansion", candidates=len(pool), selected=len(chosen))
    return [_hybrid_citation(chunk, hit, index_name, via_reference=True) for hit, chunk, index_name in chosen]


def _ensure_document_staging_indices(session: Session, project_id: UUID, versions: list[DocumentVersion], chunks_by_id: dict[UUID, Chunk], settings) -> None:
    """A query never repairs an index or embeds document content as a side effect."""
    for version in versions:
        if version.project_id != project_id:
            raise AppError("retrieval_scope_denied", "Staging version scope is invalid", status_code=403)
        # CHG-523 RETLOAD523-003: the scope check of this transaction already verified and share-locked the version.
        if not chunk_artifacts_verified(session, version):
            require_ready_chunk_artifacts(session, version)


def _hybrid_index_scopes(prefix: str, project_id: UUID, versions: list[DocumentVersion], scope: str, *,
                         profile) -> list[tuple[str, set[UUID]]]:
    """Index (or CHG-604 shared staging reference `<index>#<target>`) per group of versions; `profile` is the
    Embedding Profile all `versions` share, whose index layout names the published index."""
    if scope == "published":
        grouped: dict[str, set[UUID]] = {}
        layout = index_layout.layout_of(profile)
        for version in versions:
            if version.embedding_profile_id is None:
                raise AppError("embedding_profile_required", "Embedding Profile is required before hybrid retrieval", status_code=409)
            if version.embedding_profile_id != profile.id:
                raise AppError("retrieval_scope_invalid", "Retrieval scope is invalid", status_code=422)
            grouped.setdefault(index_layout.published_index(prefix, version.embedding_profile_id, layout), set()).add(version.id)
        return list(grouped.items())
    if scope == "staging":
        bound_scopes: list[tuple[str, set[UUID]]] = []
        for version in versions:
            if version.project_id != project_id:
                raise AppError("retrieval_scope_denied", "Staging version scope is invalid", status_code=403)
            uri = version.extraction_artifact_uri or ""
            base_name = staging_index_name(prefix, project_id, version.id)
            index_name = uri.removeprefix("opensearch://")
            if not uri.startswith("opensearch://") or not index_layout.ref_belongs_to(index_name, base_name):
                raise AppError("opensearch_index_not_ready", "OpenSearch retrieval index is not ready", status_code=409)
            bound_scopes.append((index_name, {version.id}))
        return bound_scopes
    raise AppError("retrieval_scope_invalid", "Retrieval scope is invalid", status_code=422)


def _opensearch_hybrid_search(
    index_name: str,
    project_id: UUID,
    question: str,
    query_vector: list[float],
    version_ids: list[str] | None,
    top_k: int,
    *,
    scope: str,
    mapping_version: int = 1,
) -> list[dict]:  # pragma: no cover - covered by live acceptance
    candidate_limit = max(top_k * 2, 10)
    # CHG-604 STAGE604-001: a shared staging reference searches its index, narrowed to the target.
    physical, extra = index_layout.split_ref(index_name)[0], index_layout.target_filters(index_name)
    # CHG-578 MSEARCH578-001: the vector and keyword halves go to OpenSearch in one `_msearch` request.
    vector_data, keyword_data = _opensearch_msearch(physical, [
        _vector_query_body(project_id, query_vector, version_ids, candidate_limit, scope, extra_filters=extra),
        _keyword_query_body(project_id, question, version_ids, candidate_limit, scope, mapping_version=mapping_version,
                            extra_filters=extra),
    ])
    vector_hits = vector_data.get("hits", {}).get("hits", [])
    keyword_hits = keyword_data.get("hits", {}).get("hits", [])
    if not isinstance(vector_hits, list) or not isinstance(keyword_hits, list):
        raise AppError("hybrid_retrieval_failed", "OpenSearch hybrid retrieval returned invalid hits", status_code=502)
    return fuse_ranked_hits(vector_hits, keyword_hits)[:candidate_limit]


def _select_prompt_chunks(
    hits: list[dict],
    *,
    chunks_by_id: dict[UUID, Chunk],
    chunks_by_position: dict[tuple[UUID, UUID, int], Chunk],
    project_id: UUID,
    scoped_version_ids: set[UUID],
    limit: int,
) -> list[tuple[dict, Chunk]]:
    if limit <= 0:
        return []
    _prefetch_hit_chunks(chunks_by_id, [chunk_id for chunk_id in map(_hit_chunk_id, hits) if chunk_id is not None])
    selected: list[tuple[dict, Chunk]] = []
    selected_ids: set[UUID] = set()
    for hit in hits:
        chunk = _authorized_hit_chunk(
            hit,
            chunks_by_id=chunks_by_id,
            project_id=project_id,
            scoped_version_ids=scoped_version_ids,
        )
        if chunk is None:
            continue
        promoted = (
            _content_bearing_successor(chunk, chunks_by_position)
            if is_structural_only(chunk.content)
            else None
        )
        prompt_chunk = promoted or chunk
        if prompt_chunk.id in selected_ids:
            continue
        selected.append((hit, prompt_chunk))
        selected_ids.add(prompt_chunk.id)
        if len(selected) >= limit:
            break
    return selected


def _authorized_hit_chunk(
    hit: dict,
    *,
    chunks_by_id: dict[UUID, Chunk],
    project_id: UUID,
    scoped_version_ids: set[UUID],
) -> Chunk | None:
    source = hit.get("_source", {})
    try:
        chunk_id = UUID(source["chunk_id"])
        version_id = UUID(source["document_version_id"])
        document_id = UUID(source["document_id"])
    except (KeyError, TypeError, ValueError):
        return None
    chunk = chunks_by_id.get(chunk_id)
    if (
        version_id not in scoped_version_ids
        or chunk is None
        or chunk.project_id != project_id
        or chunk.document_id != document_id
        or chunk.document_version_id != version_id
    ):
        return None
    return chunk


def _content_bearing_successor(
    chunk: Chunk,
    chunks_by_position: dict[tuple[UUID, UUID, int], Chunk],
) -> Chunk | None:
    for offset in (1, 2):
        successor = chunks_by_position.get(
            (chunk.document_id, chunk.document_version_id, chunk.chunk_index + offset)
        )
        if successor is None:
            return None
        if not _same_section_ancestry(chunk.section_path, successor.section_path):
            return None
        if is_markdown_heading_only(successor.content):
            return None
        if is_structural_only(successor.content):
            continue
        return successor
    return None


def _same_section_ancestry(left: str | list | tuple | None, right: str | list | tuple | None) -> bool:
    if not left or not right:
        return True
    left_path = (left.strip(),) if isinstance(left, str) else tuple(str(item) for item in left)
    right_path = (right.strip(),) if isinstance(right, str) else tuple(str(item) for item in right)
    common = min(len(left_path), len(right_path))
    return left_path[:common] == right_path[:common]


# CHG-523 RETLOAD523-001: the only hit fields retrieval reads (`_authorized_hit_chunk`); never the vector or text.
HIT_SOURCE_FIELDS = ("chunk_id", "document_version_id", "document_id")


def _scope_filters(project_id: UUID, version_ids: list[str] | None, scope: str) -> list[dict]:
    """`version_ids=None` is the whole project: the published index holds only live versions (CHG-602 SCOPE602-002)."""
    filters: list[dict] = [{"term": {"project_id": str(project_id)}}, {"term": {"index_scope": scope}}]
    if version_ids is not None:
        filters.append({"terms": {"document_version_id": version_ids}})
    return filters


def _keyword_query_body(
    project_id: UUID,
    question: str,
    version_ids: list[str] | None,
    top_k: int,
    scope: str,
    *,
    mapping_version: int = 1,
    extra_filters: list[dict] | None = None,
) -> dict:
    # Mapping v2 stores the complete document/heading context in the normalized
    # retrieval representation. BM25 and vector search must therefore evaluate
    # the same body. Older active v1 indices remain readable through this
    # deliberately named, read-only compatibility field list.
    fields = ["retrieval_text"] if mapping_version >= 2 else _legacy_keyword_fields()
    return {
        "size": top_k,
        "_source": list(HIT_SOURCE_FIELDS),
        "query": {
            "bool": {
                "must": [{"multi_match": {"query": question, "fields": fields}}],
                "filter": _scope_filters(project_id, version_ids, scope) + list(extra_filters or []),
            }
        },
    }


def _legacy_keyword_fields() -> list[str]:
    """Fields used only to read pre-v2 active indices during migration."""

    return [
        "retrieval_text^3",
        "document_title^2",
        "heading_path^2",
        "display_text",
        "title",
        "content",
        "markdown_content^0.25",
    ]


def _vector_query_body(project_id: UUID, query_vector: list[float], version_ids: list[str] | None, top_k: int, scope: str,
                       *, extra_filters: list[dict] | None = None) -> dict:
    """CHG-578 KNNFILTER578-001: the scope goes into `knn.filter`, so the K nearest are found among this scope's chunks.

    The published index is shared by every project on one Embedding Profile; filtering after the k-NN search could
    leave a project with few or no vector hits when other projects have nearer chunks.
    """
    return {
        "size": top_k,
        "_source": list(HIT_SOURCE_FIELDS),
        "query": {
            "knn": {
                "embedding_vector": {
                    "vector": query_vector,
                    "k": top_k,
                    "filter": {"bool": {"filter": _scope_filters(project_id, version_ids, scope) + list(extra_filters or [])}},
                }
            }
        },
    }


def _opensearch_search(index_name: str, body: dict) -> dict:  # pragma: no cover - covered by live acceptance
    from app.core.config import get_settings

    settings = get_settings()
    try:
        with opensearch_client.open_request(settings, "POST", f"{settings.opensearch_url.rstrip('/')}/{index_name}/_search",
                                            json.dumps(body).encode("utf-8"), timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise AppError("opensearch_index_not_ready", "OpenSearch retrieval index is not ready", status_code=409) from exc
        raise AppError("hybrid_retrieval_failed", "OpenSearch hybrid retrieval endpoint is unavailable", status_code=503) from exc
    except OSError as exc:
        raise AppError("hybrid_retrieval_failed", "OpenSearch hybrid retrieval endpoint is unavailable", status_code=503) from exc


def _opensearch_msearch(index_name: str, bodies: list[dict]) -> list[dict]:
    """CHG-578 MSEARCH578-001: several searches of one index in one request, with the error codes of `_opensearch_search`."""
    from app.core.config import get_settings

    settings = get_settings()
    payload = "".join(json.dumps({}) + "\n" + json.dumps(body) + "\n" for body in bodies).encode("utf-8")
    try:
        with opensearch_client.open_request(settings, "POST", f"{settings.opensearch_url.rstrip('/')}/{index_name}/_msearch",
                                            payload, timeout=10, content_type="application/x-ndjson") as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise AppError("opensearch_index_not_ready", "OpenSearch retrieval index is not ready", status_code=409) from exc
        raise AppError("hybrid_retrieval_failed", "OpenSearch hybrid retrieval endpoint is unavailable", status_code=503) from exc
    except OSError as exc:
        raise AppError("hybrid_retrieval_failed", "OpenSearch hybrid retrieval endpoint is unavailable", status_code=503) from exc
    responses = data.get("responses") if isinstance(data, dict) else None
    if not isinstance(responses, list) or len(responses) != len(bodies):
        raise AppError("hybrid_retrieval_failed", "OpenSearch hybrid retrieval returned invalid hits", status_code=502)
    for item in responses:
        if not isinstance(item, dict) or "error" in item:
            status = item.get("status") if isinstance(item, dict) else None
            if status == 404:
                raise AppError("opensearch_index_not_ready", "OpenSearch retrieval index is not ready", status_code=409)
            raise AppError("hybrid_retrieval_failed", "OpenSearch hybrid retrieval endpoint is unavailable", status_code=503)
    return responses


def _safe_excerpt(content: str | None, *, limit: int = 280) -> str | None:
    if not content:
        return None
    normalized = " ".join(content.split())
    return normalized if len(normalized) <= limit else f"{normalized[:limit].rstrip()}…"


def _first_source_page(source_mapping: list | None) -> int | None:
    if not source_mapping:
        return None
    for item in source_mapping:
        if not isinstance(item, dict):
            continue
        raw_page = item.get("page") or item.get("page_no") or item.get("source_page")
        try:
            return int(raw_page)
        except (TypeError, ValueError):
            continue
    return None
