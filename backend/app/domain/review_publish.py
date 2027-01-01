from __future__ import annotations

import json
import logging
import re
import ssl
import urllib.error
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings, shared_neo4j_driver
from app.core.errors import AppError
from app.db.models import (
    ActiveVersionManifest,
    ApprovalEvidenceManifest,
    ApprovalRequest,
    ApprovalTask,
    Chunk,
    Document,
    DocumentVersion,
    EmbeddingBuild,
    EmbeddingProfile,
    FileProcessingExecution,
    GraphSyncJob,
    PipelineRun,
    PipelineRunStep,
    Project,
    ProjectOwner,
    ReviewRecord,
    User,
)
from app.integrations import opensearch_client
from app.domain.vector_checksum import vectors_equal
from app.domain import index_layout
from app.domain.embeddings import EmbeddingBatch, load_canonical_embeddings, load_published_embeddings, resolve_index_retrieval_text
from app.domain.graph_sync_jobs import enqueue_graph_sync, notify_graph_failure
from app.domain.notifications import emit_notification_event, resolve_review_task_notifications
from app.domain.approval_access import eligible_manager_reviewer, other_owner_ids
from app.domain.search import vector_document_id
from app.services.audit import add_audit

logger = logging.getLogger(__name__)


MANAGER_REVIEW = "manager_review"
OWNER_REVIEW = "owner_review"
PUBLISH_STAGE = "publish"
GRAPH_SYNC_STAGE = "graph_sync"


@dataclass(frozen=True)
class PublishedIndexResult:
    index_name: str
    document_ids: list[str]
    checksum: str


@dataclass(frozen=True)
class GraphSyncResult:
    node_count: int
    edge_count: int


class PublishedIndexAdapter(Protocol):
    def write_published_chunks(self, *, project_id: UUID, document: Document, version: DocumentVersion, chunks: list[Chunk], vectors: list[list[float]] | None = None, profile: EmbeddingProfile | None = None) -> PublishedIndexResult:
        ...

    def delete_staging_documents(self, *, version: DocumentVersion) -> None:
        ...


class GraphSyncAdapter(Protocol):
    def wait_until_available(self) -> None:
        ...

    def sync_active_version(self, *, session: Session, project_id: UUID, document: Document, version: DocumentVersion, chunks: list[Chunk]) -> GraphSyncResult:
        ...


class LiveOpenSearchPublishedAdapter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def verify_published_build(self, *, document: Document, version: DocumentVersion,
                               chunks: list[Chunk], batch: EmbeddingBatch) -> None:
        """Bounded, read-only evidence checks; no refresh, mapping or index writes.

        Other versions may share this concrete index. Count all documents for the
        target version (including wrong-profile extras), then read exact expected
        IDs. OpenSearch is a point-in-time check, not a distributed transaction.
        """
        index = batch.build.index_name or ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", index):
            _invalid_published_evidence()
        mapping = self._read_evidence(index, "_mapping")
        if set(mapping) != {index}:
            _invalid_published_evidence()
        properties = mapping.get(index, {}).get("mappings", {}).get("properties", {})
        if not index_layout.mapping_matches_layout(properties.get("embedding_vector", {}),
                                                   mapping.get(index, {}).get("mappings", {}).get("_source"), batch.profile):
            _invalid_published_evidence()
        expected = _vector_index_mapping(batch.profile)["mappings"]["properties"]
        for name in ("index_scope", "project_id", "document_id", "document_version_id", "chunk_id",
                     "embedding_profile_id", "embedding_content_hash", "retrieval_text", "embedding_vector"):
            actual = properties.get(name, {})
            if (actual.get("type") != expected[name]["type"] or actual.get("index") is False
                    or (name == "embedding_vector" and actual.get("dimension") != batch.profile.vector_dimension)):
                _invalid_published_evidence()
        count = self._read_evidence(index, "_count", {"query": {"term": {"document_version_id": str(version.id)}}})
        if count.get("count") != len(chunks) or count.get("_shards", {}).get("failed", 0):
            _invalid_published_evidence()
        for start in range(0, len(chunks), 100):
            subset, vectors = chunks[start:start + 100], batch.vectors[start:start + 100]
            ids = [vector_document_id(batch.profile.id, version.id, chunk.id) for chunk in subset]
            payload = self._read_evidence(index, "_mget", {"ids": ids})
            rows = payload.get("docs")
            if not isinstance(rows, list) or len(rows) != len(subset):
                _invalid_published_evidence()
            for row, chunk, vector, doc_id in zip(rows, subset, vectors, ids, strict=True):
                strategy = chunk.chunk_strategy or {}
                expected_source = {
                    "index_scope": "published", "project_id": str(version.project_id),
                    "document_id": str(document.id), "document_version_id": str(version.id),
                    "chunk_id": str(chunk.id), "chunk_index": chunk.chunk_index,
                    "embedding_profile_id": str(batch.profile.id), "embedding_model_id": str(batch.model.id),
                    "vector_dimension": batch.profile.vector_dimension, "mapping_version": batch.profile.mapping_version,
                    "version_status": "published", "embedding_content_hash": chunk.embedding_content_hash,
                    "retrieval_text": resolve_index_retrieval_text(chunk, profile=batch.profile),
                    **({"vector_checksum": index_layout.layout_fields(batch.profile, vector)["vector_checksum"]}
                       if index_layout.is_current(batch.profile) else {"embedding_vector": vector}),
                    **{key: strategy.get(key) for key in ("parser_version", "chunker_version", "normalizer_version", "tokenizer_version")},
                }
                source = row.get("_source", {})
                if (row.get("found") is not True or row.get("_id") != doc_id or row.get("_index") != index
                        or not isinstance(source, dict) or any(
                            not vectors_equal(source.get(key), value) if key == "embedding_vector" else source.get(key) != value
                            for key, value in expected_source.items())):
                    _invalid_published_evidence()

    def _read_evidence(self, index: str, operation: str, payload: dict | None = None) -> dict:
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        try:
            with opensearch_client.open_request(self.settings, "POST" if payload is not None else "GET",
                    f"{self.settings.opensearch_url.rstrip('/')}/{index}/{operation}", body, timeout=10) as response:
                data = response.read(32 * 1024 * 1024 + 1)
            if len(data) > 32 * 1024 * 1024:
                _invalid_published_evidence()
            result = json.loads(data)
            if not isinstance(result, dict):
                _invalid_published_evidence()
            return result
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise AppError("published_index_not_ready", "Published index data is not ready for this version", status_code=409) from exc
            raise AppError("opensearch_published_write_failed", "OpenSearch published verification failed", status_code=502) from exc
        except (OSError, ValueError) as exc:
            raise AppError("opensearch_published_unavailable", "OpenSearch published verification is unavailable", status_code=503) from exc

    def write_published_chunks(self, *, project_id: UUID, document: Document, version: DocumentVersion, chunks: list[Chunk], vectors: list[list[float]] | None = None, profile: EmbeddingProfile | None = None) -> PublishedIndexResult:
        if version.embedding_profile_id is None:
            raise AppError("embedding_profile_required", "Embedding profile is required before publish", status_code=409)
        if vectors is None or profile is None:
            raise AppError("embedding_vectors_required", "Published OpenSearch writes require chunk vectors", status_code=409)
        if profile.id != version.embedding_profile_id or profile.model_id != version.embedding_model_id or len(vectors) != len(chunks):
            raise AppError("embedding_profile_mismatch", "Published vectors do not match the document version profile", status_code=409)
        retrieval_texts: list[str] = []
        for chunk, vector in zip(chunks, vectors, strict=True):
            if len(vector) != profile.vector_dimension:
                raise AppError("embedding_profile_mismatch", "Chunk vector dimension does not match the published index profile", status_code=409)
            retrieval_texts.append(resolve_index_retrieval_text(chunk, profile=profile))
        index = index_layout.published_index(self.settings.opensearch_index_prefix, profile.id, index_layout.layout_of(profile))
        document_ids = [vector_document_id(version.embedding_profile_id, version.id, chunk.id) for chunk in chunks]
        checksum = chunk_checksum(chunks)
        base = self.settings.opensearch_url.rstrip("/")
        self._ensure_index(base, index, profile, verify=True)
        from app.domain.extraction_pipeline import without_unread_copies  # CHG-578 TEXTCOPY578-001
        entries: list[tuple[str, str]] = []
        for chunk, doc_id, vector, retrieval_text in zip(chunks, document_ids, vectors, retrieval_texts, strict=True):
            entries.append((
                json.dumps({"index": {"_index": index, "_id": doc_id}}, ensure_ascii=False),
                json.dumps(
                    without_unread_copies({
                        "index_scope": "published",
                        "project_id": str(project_id),
                        "document_id": str(document.id),
                        "document_version_id": str(version.id),
                        "chunk_id": str(chunk.id),
                        "chunk_index": chunk.chunk_index,
                        "title": chunk.title,
                        "document_title": document.title,
                        "content": chunk.content,
                        "display_text": chunk.content,
                        "display_markdown": chunk.display_markdown,
                        "retrieval_text": retrieval_text,
                        "markdown_content": chunk.markdown_content,
                        "content_type": chunk.content_type,
                        "heading_path": chunk.heading_path or ([chunk.section_path] if chunk.section_path else []),
                        "heading_level": chunk.heading_level,
                        "page_start": chunk.page_start,
                        "page_end": chunk.page_end,
                        "sequence": chunk.sequence or chunk.chunk_index,
                        "stable_chunk_key": chunk.stable_chunk_key,
                        "embedding_content_hash": chunk.embedding_content_hash,
                        "parser_version": (chunk.chunk_strategy or {}).get("parser_version"),
                        "chunker_version": (chunk.chunk_strategy or {}).get("chunker_version"),
                        "normalizer_version": (chunk.chunk_strategy or {}).get("normalizer_version"),
                        "tokenizer_version": (chunk.chunk_strategy or {}).get("tokenizer_version"),
                        "embedding_vector": vector,
                        "embedding_profile_id": str(version.embedding_profile_id),
                        "embedding_model_id": str(version.embedding_model_id) if version.embedding_model_id else None,
                        "vector_dimension": profile.vector_dimension,
                        "mapping_version": profile.mapping_version,
                        "version_status": "published",
                        "published_at": datetime.now(UTC).isoformat(),
                        # SOURCE604-001: a layout-3 index keeps the vector checksum instead of the vector in `_source`.
                        **index_layout.layout_fields(profile, vector),
                    }, int(profile.mapping_version or 1)),
                    ensure_ascii=False,
                ),
            ))
        from app.domain.extraction_pipeline import BULK_TIMEOUT_SECONDS, bulk_batches, validate_bulk_result, with_refresh
        # The bulk write goes in size-bounded batches, each checked.
        # PUBIDX506-001: return once the next refresh makes the chunks searchable (no fixed delay, no forced refresh).
        # CHG-575 PERF575-004: only the last batch waits; its refresh covers the earlier batches too.
        for refresh, body, batch_ids in with_refresh(bulk_batches(entries, list(document_ids))):  # CHG-520 IDX520-001
            payload = self.request("POST", f"{base}/_bulk{refresh}", body,
                                   content_type="application/x-ndjson", read_json=True, timeout=BULK_TIMEOUT_SECONDS)
            # FIX516-002: a bulk HTTP 200 can still hold failed items; publish only when every chunk was indexed.
            validate_bulk_result(payload, index=index, document_ids=batch_ids,
                                 error_code="opensearch_published_write_failed", message="OpenSearch published operation failed")
        return PublishedIndexResult(index_name=index, document_ids=document_ids, checksum=checksum)

    def delete_staging_documents(self, *, version: DocumentVersion) -> None:
        if not version.extraction_artifact_uri or not version.extraction_artifact_uri.startswith("opensearch://"):
            return
        ref = version.extraction_artifact_uri.removeprefix("opensearch://")
        # CHG-604: a shared staging reference deletes only its target's documents of this version.
        index_layout.ref_delete(self, ref, project_id=version.project_id, version_id=version.id)

    def staging_index_exists(self, *, version: DocumentVersion) -> bool:
        if not version.extraction_artifact_uri or not version.extraction_artifact_uri.startswith("opensearch://"):
            return False
        ref = version.extraction_artifact_uri.removeprefix("opensearch://")
        if index_layout.is_shared(ref):
            return index_layout.ref_exists(self, ref)
        index = ref
        base = self.settings.opensearch_url.rstrip("/")
        try:
            with opensearch_client.open_request(self.settings, "HEAD", f"{base}/{index}", timeout=10) as response:
                return response.status < 400
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise AppError("opensearch_published_write_failed", "OpenSearch staging verification failed", status_code=502) from exc
        except OSError as exc:
            raise AppError("opensearch_published_unavailable", "OpenSearch published endpoint is unavailable", status_code=503) from exc

    def request(self, method: str, url: str, body: bytes = b"", *, content_type: str = "application/json",
                allow_existing_index: bool = False, allow_missing: bool = False, read_json: bool = False,
                timeout: float = 10) -> object:
        """One published-index request through the shared OpenSearch client, with the published error codes."""
        return opensearch_client.request(self.settings, method, url, body, errors=opensearch_client.PUBLISHED_ERRORS,
                                         content_type=content_type, allow_existing_index=allow_existing_index,
                                         allow_missing=allow_missing, read_json=read_json, timeout=timeout)

    def _request(self, method: str, url: str, body: bytes, *, context: ssl.SSLContext | None = None, content_type: str,
                 allow_existing_index: bool = False, allow_missing: bool = False, read_json: bool = False,
                 timeout: float = 10) -> object:
        """Former entry point kept for its test callers; `context` is ignored (the shared client owns TLS)."""
        return self.request(method, url, body, content_type=content_type, allow_existing_index=allow_existing_index,
                            allow_missing=allow_missing, read_json=read_json, timeout=timeout)

    def _ensure_index(self, base: str, index: str, profile: EmbeddingProfile, *, verify: bool = True) -> None:
        # CHG-579: a single-node cluster gets no replica it could never place; CHG-604: shards of a layout-3 index.
        mapping = index_layout.apply_index_settings(_vector_index_mapping(profile), profile, self.settings)
        try:
            self.request("PUT", f"{base}/{index}", json.dumps(mapping).encode("utf-8"), allow_existing_index=False)
        except AppError:
            self.request("PUT", f"{base}/{index}/_mapping", json.dumps(mapping["mappings"]).encode("utf-8"))
        # CHG-615 FIXSTG615-001: an index another worker has just created answers 503 until its primary shards are
        # active (the shared published index of a profile is created by its first publish), so wait for them;
        # OpenSearch answers 408 when the wait times out, which fails the write as before.
        self.request("GET", f"{base}/_cluster/health/{index}?wait_for_status=yellow&timeout=30s", timeout=35)
        if not verify:
            return
        try:
            with opensearch_client.open_request(self.settings, "GET", f"{base}/{index}/_mapping", timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AppError("vector_index_not_ready", "OpenSearch published vector mapping could not be verified", status_code=503) from exc
        mappings = next(iter(payload.values()), {}).get("mappings", {})
        properties = mappings.get("properties", {})
        vector_field = properties.get("embedding_vector") if isinstance(properties, dict) else None
        if not index_layout.mapping_matches_layout(vector_field, mappings.get("_source"), profile):
            raise AppError("vector_index_not_ready", "OpenSearch published vector mapping is not ready", status_code=409)


class LiveNeo4jGraphSyncAdapter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def wait_until_available(self) -> None:
        from app.domain.graph_reconciliation import Neo4jProjectionStore
        Neo4jProjectionStore(self.settings).wait_until_available()

    def sync_active_version(self, *, session: Session, project_id: UUID, document: Document, version: DocumentVersion, chunks: list[Chunk]) -> GraphSyncResult:
        from app.domain.chunk_references import resolve_pending_for
        from app.domain.graph_layers import refresh_document_state, refresh_document_tags
        from app.domain.graph_reconciliation import synchronize_graph
        from app.domain.graph_references import sync_reference_edges
        result = synchronize_graph(session, self.settings, project_id, document.id, version.id)
        # CHG-607 GRAPHDATA607-001: the layered graph's state of this document follows the new live version.
        refresh_document_state(session, [document.id])
        # CHG-442 REF442-005 / CHG-607 REFSYNC607-001..002: references this document's name can resolve are retried,
        # and only the edges touching the changed documents are synchronized.
        _, sources = resolve_pending_for(session, project_id, [document.title])
        reference_edges = sync_reference_edges(session, self.settings, project_id, {document.id, *sources})
        refresh_document_tags(session, [document.id])
        return GraphSyncResult(len(result.graph["nodes"]), len(result.graph["edges"]) + reference_edges)

    def delete_version(self, *, version_id: UUID) -> None:
        # CHG-525 GRAPHPERF525-003: the process-wide driver and its connection pool, not a new driver per call.
        with shared_neo4j_driver(self.settings).session(database=self.settings.neo4j_database) as session:
            session.execute_write(_delete_version_graph, version_id)
            remaining = session.execute_read(_count_version_graph, version_id)
            if remaining:
                raise AppError("project_archive_graph_delete_unverified", "Archived project graph version still exists after deletion", status_code=503)


def _delete_version_chunks(tx, version_id: UUID) -> None:
    # FIX516-006 (GRRES-001): only Tags this version used are candidates, and only a Tag left with no
    # relationship at all is removed (plain DELETE). Tags of other versions, documents or projects stay.
    candidates = tx.run(
        """
        MATCH (v:DocumentVersion {id: $version_id})
        OPTIONAL MATCH (v)-[:VERSION_HAS_TAG]->(vt:Tag)
        OPTIONAL MATCH (v)-[:VERSION_HAS_CHUNK]->(:Chunk)-[:CHUNK_HAS_TAG]->(ct:Tag)
        RETURN collect(DISTINCT vt.id) + collect(DISTINCT ct.id) AS ids
        """,
        version_id=str(version_id),
    ).single()
    tag_ids = sorted({str(value) for value in (candidates["ids"] if candidates else []) if value})
    tx.run(
        """
        MATCH (v:DocumentVersion {id: $version_id})-[:VERSION_HAS_CHUNK]->(c:Chunk)
        DETACH DELETE c
        """,
        version_id=str(version_id),
    )
    tx.run(
        """
        MATCH (v:DocumentVersion {id: $version_id})-[r:VERSION_HAS_TAG]->(:Tag)
        DELETE r
        """,
        version_id=str(version_id),
    )
    if tag_ids:
        tx.run("MATCH (t:Tag) WHERE t.id IN $tag_ids AND NOT (t)--() DELETE t", tag_ids=tag_ids)


def _delete_version_graph(tx, version_id: UUID) -> None:
    _delete_version_chunks(tx, version_id)
    tx.run(
        """
        MATCH (v:DocumentVersion {id: $version_id})
        DETACH DELETE v
        """,
        version_id=str(version_id),
    )


def _count_version_graph(tx, version_id: UUID) -> int:
    record = tx.run(
        "MATCH (v:DocumentVersion {id: $version_id}) RETURN count(v) AS count",
        version_id=str(version_id),
    ).single()
    return int(record["count"]) if record is not None else 0


def document_processing_finalizing(session: Session, version_id: UUID) -> bool:
    """CHG-426 REL426-019: the worker finalizer must release the document execution
    (which requires pipeline submission_ready) before review can advance the pipeline."""
    return session.scalar(select(FileProcessingExecution.id).join(PipelineRun, PipelineRun.id == FileProcessingExecution.run_id)
        .where(PipelineRun.document_version_id == version_id, FileProcessingExecution.kind == "document",
               FileProcessingExecution.released_at.is_(None)).limit(1)) is not None


def submit_review(
    *,
    session: Session,
    actor_user_id: UUID,
    version: DocumentVersion,
    owner_user_id: UUID | None,
    request_id: str | None,
    evidence_revision: str,
    evidence_manifest: dict,
    evidence_generated_at: datetime,
) -> ApprovalRequest:
    if version.status != "submission_ready":
        raise AppError("version_not_submission_ready", "Document version is not ready for review", status_code=409)
    if document_processing_finalizing(session, version.id):
        raise AppError("document_processing_finalizing",
            "Document processing is still finalizing; submit for review again in a few seconds", status_code=409)
    existing = session.scalar(select(ApprovalRequest).where(ApprovalRequest.document_version_id == version.id, ApprovalRequest.status.in_(("pending_manager_review", "pending_owner_review", "approved"))))
    if existing:
        raise AppError("approval_already_in_progress", "Document version already has an active approval request", status_code=409)
    submitter = session.get(User, actor_user_id)
    if submitter is None or not submitter.is_active:
        raise AppError("submitter_not_found", "Submitter is unavailable", status_code=403)
    route = resolve_review_route(session, submitter.id, version.project_id)
    if route.mode == "unavailable":
        # REVROUTE467-004: nothing is created; the server recomputes the route at submission time.
        raise AppError("review_route_unavailable", "No eligible reviewer is available for this submission", status_code=409,
                       details={"reason": route.reason})
    assignee_id, original_manager_id, assignment_reason = route.reviewer_id, route.original_manager_id, route.reason
    delegated_from = original_manager_id if assignee_id is not None and assignee_id != original_manager_id else None
    fallback = route.mode == "project_owner_fallback"
    now = datetime.now(UTC)
    manifest_hash = sha256(
        json.dumps(evidence_manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    if manifest_hash != evidence_revision:
        raise AppError("submission_evidence_integrity_failed", "Submission evidence revision does not match its manifest", status_code=409)
    request = ApprovalRequest(project_id=version.project_id, document_id=version.document_id, document_version_id=version.id, submitter_id=actor_user_id, owner_user_id=owner_user_id or actor_user_id, evidence_revision=evidence_revision, status="pending_owner_review" if fallback else "pending_manager_review", review_route=route.mode, review_route_reason=route.reason if fallback else None, submitted_at=now, created_at=now)
    session.add(request)
    session.flush()
    session.add(
        ApprovalEvidenceManifest(
            approval_request_id=request.id,
            project_id=version.project_id,
            document_id=version.document_id,
            document_version_id=version.id,
            evidence_revision=evidence_revision,
            manifest_hash=manifest_hash,
            manifest=evidence_manifest,
            generated_at=evidence_generated_at,
            submitted_at=now,
            created_by=actor_user_id,
        )
    )
    if fallback:
        # REVROUTE467-006: the manager stage is waived; any Project Owner other than the submitter decides.
        task = ApprovalTask(approval_request_id=request.id, project_id=version.project_id, document_id=version.document_id, document_version_id=version.id, submitter_id=actor_user_id, assignee_user_id=None, original_manager_user_id=original_manager_id, review_stage=OWNER_REVIEW, status="pending", submitted_at=now, created_at=now)
    else:
        task = ApprovalTask(approval_request_id=request.id, project_id=version.project_id, document_id=version.document_id, document_version_id=version.id, submitter_id=actor_user_id, assignee_user_id=assignee_id, original_manager_user_id=original_manager_id, review_stage=MANAGER_REVIEW, status="pending", submitted_at=now, created_at=now)
    session.add(task)
    session.flush()
    request.current_task_id = task.id
    if fallback:
        version.status = "pending_owner_review"
        _complete_pipeline_step(session, version.id, MANAGER_REVIEW, "Manager review waived: no eligible manager; Project Owner fallback")
        _mark_pipeline_waiting(session, version.id, OWNER_REVIEW, "project_owner")
        for owner_id in route.owner_ids:
            _notify(session, owner_id, version.project_id, "review.owner.pending", "待 Project Owner 審核", f"文件版本 {version.version_label} 沒有可審核的主管，依系統設定由 Project Owner 審核", _version_payload(session, version, approval_task_id=str(task.id)))
    else:
        version.status = "pending_manager_review"
        _mark_pipeline_waiting(session, version.id, MANAGER_REVIEW, "manager")
        _notify(session, assignee_id, version.project_id, "review.manager.pending", "待主管審核", f"文件版本 {version.version_label} 等待主管審核", _version_payload(session, version, approval_task_id=str(task.id)))
    add_audit(session, actor_user_id=actor_user_id, action="approval.submit", resource_type="document_version", resource_id=version.id, result="success", request_id=request_id, summary={"approval_request_id": str(request.id), "review_route": route.mode, "manager_user_id": str(assignee_id) if assignee_id else None, "original_manager_user_id": str(original_manager_id) if original_manager_id else None, "delegated_from_user_id": str(delegated_from) if delegated_from else None, "manager_assignment_reason": assignment_reason, **({"manager_review_waived": True} if fallback else {})})
    return request


def approve_task(*, session: Session, actor_user_id: UUID, task: ApprovalTask, lock_version: int, comment: str | None, request_id: str | None) -> ApprovalTask:
    _ensure_pending_task(task, lock_version)
    request = _approval_request(session, task.approval_request_id)
    version = _version(session, task.document_version_id)
    now = datetime.now(UTC)
    task.status = "approved"
    task.completed_at = now
    task.lock_version += 1
    # The task's open review notifications end with it.
    resolve_review_task_notifications(session, document_version_id=task.document_version_id, approval_task_id=task.id,
                                      reason="review_task_approved")  # CHG-520 NOTIF520-001
    session.add(ReviewRecord(project_id=task.project_id, document_id=task.document_id, document_version_id=task.document_version_id, review_stage=task.review_stage, reviewer_id=actor_user_id, delegated_from_user_id=_delegated_from(task, actor_user_id), status="approved", comment=comment, created_at=now))
    if task.review_stage == MANAGER_REVIEW:
        _complete_pipeline_step(session, version.id, MANAGER_REVIEW, "Manager review approved")
        owner_task = ApprovalTask(approval_request_id=request.id, project_id=task.project_id, document_id=task.document_id, document_version_id=task.document_version_id, submitter_id=task.submitter_id, assignee_user_id=None, review_stage=OWNER_REVIEW, status="pending", submitted_at=now, created_at=now)
        session.add(owner_task)
        session.flush()
        request.status = "pending_owner_review"
        request.current_task_id = owner_task.id
        version.status = "pending_owner_review"
        _mark_pipeline_waiting(session, version.id, OWNER_REVIEW, "project_owner")
        # The submitter gets no Owner-review notice for their own submission.
        for owner_id in session.scalars(select(ProjectOwner.user_id).where(ProjectOwner.project_id == task.project_id,
                                                                            ProjectOwner.user_id != task.submitter_id)):  # SELFREV471-005
            _notify(session, owner_id, task.project_id, "review.owner.pending", "待 Owner 審核", f"文件版本 {version.version_label} 等待 Project Owner 審核", _version_payload(session, version, approval_task_id=str(owner_task.id)))
    elif task.review_stage == OWNER_REVIEW:
        request.status = "approved"
        request.current_task_id = None
        request.approved_at = now
        version.status = "approved"
        _complete_pipeline_step(session, version.id, OWNER_REVIEW, "Project Owner review approved")
        _mark_pipeline_waiting(session, version.id, PUBLISH_STAGE, "publisher")
        _notify(session, task.submitter_id, task.project_id, "review.approved", "審核已通過，等待發布", f"文件版本 {version.version_label} 已通過審核", _version_payload(session, version))
    add_audit(session, actor_user_id=actor_user_id, action=f"approval.{task.review_stage}.approve", resource_type="approval_task", resource_id=task.id, result="success", request_id=request_id, summary={"comment": comment})
    return task


def reject_task(*, session: Session, actor_user_id: UUID, task: ApprovalTask, lock_version: int, comment: str, request_id: str | None,
                owner_fallback: bool = False, administration: bool = False) -> ApprovalTask:
    if not comment.strip():
        raise AppError("rejection_reason_required", "Rejection reason is required", status_code=422)
    _ensure_pending_task(task, lock_version)
    request = _approval_request(session, task.approval_request_id)
    version = _version(session, task.document_version_id)
    now = datetime.now(UTC)
    task.status = "rejected"
    task.completed_at = now
    task.lock_version += 1
    # The task's open review notifications end with it.
    resolve_review_task_notifications(session, document_version_id=task.document_version_id, approval_task_id=task.id,
                                      reason="review_task_rejected")  # CHG-520 NOTIF520-001
    request.status = "rejected"
    request.current_task_id = None
    version.status = "review_rejected"
    version.inactive_reason = "review_rejected"
    _mark_pipeline_rejected(session, version.id, task.review_stage, "Review rejected")
    session.add(ReviewRecord(project_id=task.project_id, document_id=task.document_id, document_version_id=task.document_version_id, review_stage=task.review_stage, reviewer_id=actor_user_id, delegated_from_user_id=(task.assignee_user_id or task.original_manager_user_id) if owner_fallback else (None if administration else _delegated_from(task, actor_user_id)), status="rejected", decision_source="administration" if administration else ("project_owner_fallback" if owner_fallback else "reviewer"), comment=comment, created_at=now))
    _notify(session, task.submitter_id, task.project_id, "review.rejected", "審核已退回", f"文件版本 {version.version_label} 已退回，請建立新 revision 修正後重新送審", _version_payload(session, version, reason=comment))
    add_audit(session, actor_user_id=actor_user_id, action=f"approval.{task.review_stage}.reject", resource_type="approval_task", resource_id=task.id, result="success", request_id=request_id, summary={"comment": comment, **({"owner_fallback": True} if owner_fallback else {}), **({"administration": True} if administration else {})})
    from app.domain.staging_retention import schedule_retention
    schedule_retention(session, version, request.id, now)
    return task


def _record_publication_graph_failure(session: Session, *, actor_user_id: UUID, document: Document, version: DocumentVersion,
                                      request_id: str | None, started: datetime, exc: AppError) -> None:
    # Publication must remain uncommitted on graph failure. Persist only
    # failure/audit/notification evidence in a fresh transaction, not the
    # tentative manifest or published state.
    scope = (version.project_id, document.id, version.id)
    session.rollback()
    project = session.scalar(select(Project).where(Project.id == scope[0]).with_for_update())
    graph_job = GraphSyncJob(project_id=scope[0], document_id=scope[1], document_version_id=scope[2],
        project_generation=project.work_generation if project else 0, requested_by_user_id=actor_user_id,
        request_id=request_id, trigger_type="document_published", status="failed", error_code=exc.code,
        error_message="Graph synchronization failed", created_at=started, completed_at=datetime.now(UTC))
    session.add(graph_job)
    session.flush()
    _fail_pipeline_step(session, version.id, GRAPH_SYNC_STAGE, exc.message)
    add_audit(session, actor_user_id=actor_user_id, action="graph_sync.failed", resource_type="document_version", resource_id=version.id, result="failed", request_id=request_id, summary={"code": exc.code})
    notify_graph_failure(session, graph_job)
    # CHG-602 SCOPE602-001: the documents just written for this version are not live; remove them.
    if project is not None:
        from app.domain.published_index_reconcile import enqueue_published_index_reconcile
        enqueue_published_index_reconcile(session, project=project, document_id=scope[1])
    session.commit()


def publish_version(
    *,
    session: Session,
    actor_user_id: UUID,
    document: Document,
    version: DocumentVersion,
    lock_version: int,
    request_id: str | None,
    search_adapter: PublishedIndexAdapter,
    graph_adapter: GraphSyncAdapter,
) -> tuple[ActiveVersionManifest, PublishedIndexResult, GraphSyncJob]:
    started = datetime.now(UTC)
    # GRAPHLOCK640-001: without Neo4j nothing can be published, so say so before locking the project; otherwise the
    # publications and uploads of one project wait for each other's attempts. A request that is refused anyway goes on
    # to its own error below.
    if version.lock_version == lock_version and version.status in {"approved", "inactive", "active"}:
        try:
            graph_adapter.wait_until_available()
        except AppError as exc:
            _record_publication_graph_failure(session, actor_user_id=actor_user_id, document=document, version=version,
                                              request_id=request_id, started=started, exc=exc)
            raise
    project = session.scalar(select(Project).where(Project.id == version.project_id).with_for_update().execution_options(populate_existing=True))
    if project is None or project.status != "active":
        raise AppError("project_archived", "Archived projects cannot publish document versions", status_code=409)
    session.refresh(version, with_for_update=True)
    if version.lock_version != lock_version:
        raise AppError("stale_document_version", "Document version was changed by another request", status_code=409)
    if version.status not in {"approved", "inactive", "active"}:
        raise AppError("version_not_publishable", "Only approved or previously published compatible versions can be published", status_code=409)
    if version.embedding_profile_id is None:
        raise AppError("embedding_profile_required", "Embedding profile is required before publish", status_code=409)
    chunks = list(
        session.scalars(
            select(Chunk)
            .where(Chunk.document_version_id == version.id, Chunk.status == "active")
            .order_by(Chunk.chunk_index)
        )
    )
    if not chunks:
        raise AppError("publish_chunks_required", "Published version requires chunks", status_code=409)
    project = _project(session, version.project_id)
    embedding_batch = load_canonical_embeddings(session, project=project, version=version, chunks=chunks)
    _start_pipeline_step(session, version.id, PUBLISH_STAGE, "Publishing approved version")
    _complete_pipeline_step(session, version.id, PUBLISH_STAGE, "Publish authorized")
    _start_pipeline_step(session, version.id, "production_index", "Writing published index")
    try:
        index_result = search_adapter.write_published_chunks(
            project_id=version.project_id,
            document=document,
            version=version,
            chunks=chunks,
            vectors=embedding_batch.vectors,
            profile=embedding_batch.profile,
        )
    except AppError as exc:
        _fail_pipeline_step(session, version.id, "production_index", exc.message)
        _remove_unpublished_documents(search_adapter, version)
        raise
    if len(index_result.document_ids) != len(chunks):
        _fail_pipeline_step(session, version.id, "production_index", "Published index chunk count does not match")
        raise AppError("published_index_verification_failed", "Published index chunk count does not match", status_code=502)
    _complete_pipeline_step(session, version.id, "production_index", "Published index written")
    now = datetime.now(UTC)
    existing_manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document.id).with_for_update())
    old_version_id = existing_manifest.document_version_id if existing_manifest else None
    build = _embedding_build(session, version, index_result, len(chunks))
    generation = (existing_manifest.publication_generation + 1) if existing_manifest else 1
    if existing_manifest is None:
        manifest = ActiveVersionManifest(project_id=version.project_id, document_id=document.id, document_version_id=version.id, embedding_profile_id=version.embedding_profile_id, embedding_build_id=build.id, publication_generation=generation, index_ready=True, lock_version=1)
        session.add(manifest)
        session.flush()
    else:
        manifest = existing_manifest
        manifest.document_version_id = version.id
        manifest.embedding_profile_id = version.embedding_profile_id
        manifest.embedding_build_id = build.id
        manifest.publication_generation = generation
        manifest.index_ready = True
        manifest.lock_version += 1
    if old_version_id and old_version_id != version.id:
        old_version = session.get(DocumentVersion, old_version_id)
        if old_version:
            old_version.status = "inactive"
            old_version.inactive_reason = "superseded"
    version.status = "active"
    version.published_at = now
    version.published_by = actor_user_id
    version.inactive_reason = None
    version.lock_version += 1
    document.status = "active"
    if document.first_published_at is None:
        document.first_published_at = now  # CHG-608 REPORTIDX608-001: a republish keeps the first time
    # CHG-602 SCOPE602-001: after this commit the previous version's index documents are removed.
    from app.domain.published_index_reconcile import enqueue_published_index_reconcile
    enqueue_published_index_reconcile(session, project=project, document_id=document.id)
    graph_job = GraphSyncJob(project_id=version.project_id, document_id=document.id, document_version_id=version.id, trigger_type="document_published", status="running", created_at=now)
    session.add(graph_job)
    session.flush()
    _start_pipeline_step(session, version.id, GRAPH_SYNC_STAGE, "Synchronizing knowledge graph")
    try:
        graph_result = graph_adapter.sync_active_version(session=session, project_id=version.project_id, document=document, version=version, chunks=chunks)
        graph_job.status = "completed"
        graph_job.node_count = graph_result.node_count
        graph_job.edge_count = graph_result.edge_count
        graph_job.completed_at = datetime.now(UTC)
        _complete_pipeline_publication(session, version.id)
    except AppError as exc:
        _record_publication_graph_failure(session, actor_user_id=actor_user_id, document=document, version=version,
                                          request_id=request_id, started=now, exc=exc)
        raise
    # CHG-520 PUB520-001: the staging index goes only after the graph is synchronized; a graph failure rolls the
    # publication back and the version still needs it (document chat test). The graph cannot be rolled back, so a
    # failed delete leaves an unused index instead of undoing the publication.
    try:
        search_adapter.delete_staging_documents(version=version)
    except AppError as exc:
        logger.warning("publish_staging_index_delete_failed", extra={"document_version_id": str(version.id), "error_code": exc.code})
    request = session.scalar(select(ApprovalRequest).where(ApprovalRequest.document_version_id == version.id).order_by(desc(ApprovalRequest.created_at)).limit(1))
    if request:
        request.status = "published"
        request.published_at = now
    _notify(session, version.published_by, version.project_id, "document.published", "文件版本已發布", f"文件版本 {version.version_label} 已正式發布", _version_payload(session, version, manifest_id=str(manifest.id)))
    add_audit(session, actor_user_id=actor_user_id, action="document_version.publish", resource_type="document_version", resource_id=version.id, result="success", request_id=request_id, summary={"manifest_id": str(manifest.id), "generation": generation, "opensearch_index": index_result.index_name, "graph_sync_job_id": str(graph_job.id)})
    return manifest, index_result, graph_job


def switch_active_version(
    *,
    session: Session,
    actor_user_id: UUID,
    document: Document,
    version: DocumentVersion,
    lock_version: int,
    impact_confirmed: bool,
    audit_reason: str,
    request_id: str | None,
    settings: Settings | None = None,
) -> tuple[ActiveVersionManifest, GraphSyncJob]:
    with session.no_autoflush:
        project = session.scalar(select(Project).where(Project.id == version.project_id).with_for_update().execution_options(populate_existing=True))
        if project is None or project.status != "active":
            raise AppError("project_archived", "Archived projects cannot switch document versions", status_code=409)
        # Same parent-first order as edits/archive/reconciliation; refresh after waits.
        document = session.scalar(select(Document).where(Document.id == document.id,
            Document.project_id == project.id).with_for_update().execution_options(populate_existing=True))
        if document is None or document.is_deleted or document.status == "deleted":
            raise AppError("document_not_found", "Document was not found", status_code=404)
        session.refresh(version, with_for_update=True)
        if version.project_id != project.id or version.document_id != document.id:
            raise AppError("document_version_not_found", "Document version was not found", status_code=404)
        if not impact_confirmed:
            raise AppError("impact_confirmation_required", "Active version switch requires impact confirmation", status_code=422)
        if not audit_reason.strip():
            raise AppError("switch_reason_required", "Active version switch requires an audit reason", status_code=422)
        if version.lock_version != lock_version:
            raise AppError("stale_document_version", "Document version was changed by another request", status_code=409)
        if version.status not in {"inactive", "active"} or version.published_at is None:
            raise AppError("version_not_switchable", "Only previously published versions can be switched active", status_code=409)
        if version.embedding_profile_id is None:
            raise AppError("embedding_profile_required", "Embedding profile is required before switch", status_code=409)
        existing_manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document.id).with_for_update().execution_options(populate_existing=True))
        if existing_manifest is None or existing_manifest.project_id != project.id or not existing_manifest.index_ready:
            raise AppError("active_manifest_required", "Current active manifest is required before switching", status_code=409)
        if existing_manifest.document_version_id == version.id:
            raise AppError("version_already_active", "Document version is already active", status_code=409)
        if existing_manifest.embedding_profile_id != version.embedding_profile_id:
            raise AppError("embedding_profile_incompatible", "Embedding profile is incompatible with the active manifest", status_code=409)
        build = session.scalar(select(EmbeddingBuild).where(EmbeddingBuild.document_version_id == version.id, EmbeddingBuild.embedding_profile_id == version.embedding_profile_id, EmbeddingBuild.status == "published").order_by(desc(EmbeddingBuild.build_revision)).limit(1).execution_options(populate_existing=True))
        if build is None:
            raise AppError("canonical_embedding_build_required", "A published canonical embedding build is required", status_code=409)
        if not build.index_name:
            raise AppError("published_index_not_ready", "Published index data is not ready for this version", status_code=409)
        chunks = list(session.scalars(select(Chunk).where(Chunk.document_version_id == version.id, Chunk.status == "active")
            .order_by(Chunk.chunk_index).execution_options(populate_existing=True)))
        if not chunks:
            raise AppError("publish_chunks_required", "Switchable version requires chunks", status_code=409)
        # CHG-602 SCOPE602-001: the published index holds only live versions. A target version whose documents were
        # removed is written again from its stored vectors (no provider call); documents that are present are checked
        # read-only as before, so a mismatched index is still refused. The previous version is removed after the commit.
        from app.domain.published_index_reconcile import enqueue_published_index_reconcile, version_document_count
        adapter = LiveOpenSearchPublishedAdapter(settings or get_settings())
        batch = load_published_embeddings(session, project=project, version=version, chunks=chunks, build=build)
        canonical_index = index_layout.published_index(adapter.settings.opensearch_index_prefix, batch.profile.id,
                                                       index_layout.layout_of(batch.profile))
        if build.index_name == canonical_index and version_document_count(adapter, adapter.settings, build.index_name, version.id) == 0:
            written = adapter.write_published_chunks(project_id=project.id, document=document, version=version, chunks=chunks,
                                                     vectors=batch.vectors, profile=batch.profile)
            if len(written.document_ids) != len(chunks):
                raise AppError("published_index_verification_failed", "Published index chunk count does not match", status_code=502)
        adapter.verify_published_build(document=document, version=version, chunks=chunks, batch=batch)
        enqueue_published_index_reconcile(session, project=project, document_id=document.id)

        old_version = session.get(DocumentVersion, existing_manifest.document_version_id, populate_existing=True, with_for_update=True)
        if old_version is None or old_version.project_id != project.id or old_version.document_id != document.id:
            raise AppError("active_manifest_required", "Current active manifest scope is invalid", status_code=409)
    if old_version and old_version.id != version.id:
        old_version.status = "inactive"
        old_version.inactive_reason = "superseded"
    existing_manifest.document_version_id = version.id
    existing_manifest.embedding_build_id = build.id
    existing_manifest.publication_generation += 1
    existing_manifest.index_ready = True
    existing_manifest.lock_version += 1
    version.status = "active"
    version.inactive_reason = None
    version.lock_version += 1
    document.status = "active"
    existing_manifest.published_at = version.published_at or existing_manifest.published_at
    # CHG-607 GRAPHDATA607-001: counts and tags follow the switched version now; its edges follow when the graph
    # synchronization job completes (graph_sync_jobs), together with the version graph in Neo4j.
    from app.domain.graph_layers import refresh_document_graph
    refresh_document_graph(session, [document.id])

    graph_job = enqueue_graph_sync(
        session,
        project_id=version.project_id,
        document_id=document.id,
        document_version_id=version.id,
        trigger_type="active_version_switched",
        requested_by_user_id=actor_user_id,
        request_id=request_id,
    )
    _notify(session, actor_user_id, version.project_id, "document.active_switched", "生效版本已切換", f"文件版本 {version.version_label} 已切換為正式生效版本", _version_payload(session, version, manifest_id=str(existing_manifest.id)))
    add_audit(session, actor_user_id=actor_user_id, action="document_version.switch_active", resource_type="document_version", resource_id=version.id, result="success", request_id=request_id, summary={"manifest_id": str(existing_manifest.id), "generation": existing_manifest.publication_generation, "graph_sync_job_id": str(graph_job.id), "reason": audit_reason})
    return existing_manifest, graph_job


def _remove_unpublished_documents(search_adapter, version: DocumentVersion) -> None:
    """A failed publish of a version that is not live leaves no documents in the published index (SCOPE602-001)."""
    if version.status == "active" or not hasattr(search_adapter, "request"):
        return
    from app.domain.published_index_reconcile import delete_version_documents
    try:
        delete_version_documents(search_adapter, search_adapter.settings, version.id)
    except AppError as exc:
        logger.warning("publish_partial_index_delete_failed", extra={"document_version_id": str(version.id), "error_code": exc.code})


def _invalid_published_evidence() -> None:
    raise AppError("published_index_evidence_invalid", "Published index evidence does not match this version", status_code=409)


def published_index_name(prefix: str, embedding_profile_id: UUID) -> str:
    """The layout-1 published index name (CHG-604: layout-aware callers use `index_layout.published_index`)."""
    return f"{prefix}-published-profile-{str(embedding_profile_id)[:8]}".lower()


def _project(session: Session, project_id: UUID) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    return project


def _vector_index_mapping(profile: EmbeddingProfile) -> dict[str, object]:
    mapping_version = int(getattr(profile, "mapping_version", 1) or 1)
    source_text_mapping = (
        {"type": "text", "index": False}
        if mapping_version >= 2
        else {"type": "text"}
    )
    mapping = {
        "settings": {"index": {"knn": True}},
        "mappings": {
            "properties": {
                "index_scope": {"type": "keyword"},
                "project_id": {"type": "keyword"},
                "document_id": {"type": "keyword"},
                "document_version_id": {"type": "keyword"},
                "chunk_id": {"type": "keyword"},
                "chunk_index": {"type": "integer"},
                "title": {"type": "text"},
                "document_title": {"type": "text"},
                "content": dict(source_text_mapping),
                "display_text": dict(source_text_mapping),
                # Renderer source is never a retrieval field, including while
                # reading legacy profiles.
                "display_markdown": {"type": "text", "index": False},
                "retrieval_text": {"type": "text"},
                **({"search_text_revision": {"type": "integer"}} if mapping_version >= 2 else {}),
                "markdown_content": dict(source_text_mapping),
                "content_type": {"type": "keyword"},
                "heading_path": {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 512}}},
                "heading_level": {"type": "integer"},
                "page_start": {"type": "integer"},
                "page_end": {"type": "integer"},
                "sequence": {"type": "integer"},
                "stable_chunk_key": {"type": "keyword"},
                "embedding_content_hash": {"type": "keyword"},
                "parser_version": {"type": "keyword"},
                "chunker_version": {"type": "keyword"},
                "normalizer_version": {"type": "keyword"},
                "tokenizer_version": {"type": "keyword"},
                "embedding_vector": {
                    "type": "knn_vector",
                    "dimension": profile.vector_dimension,
                    "method": {
                        "name": "hnsw",
                        "space_type": "cosinesimil",
                        "engine": "lucene",
                    },
                },
                "embedding_profile_id": {"type": "keyword"},
                "embedding_model_id": {"type": "keyword"},
                "vector_dimension": {"type": "integer"},
                "mapping_version": {"type": "integer"},
                "version_status": {"type": "keyword"},
                "published_at": {"type": "date"},
            }
        },
    }
    return index_layout.apply_layout(mapping, profile)


def chunk_checksum(chunks: list[Chunk]) -> str:
    payload = [
        {
            "id": str(chunk.id),
            "stable_chunk_key": chunk.stable_chunk_key,
            "display_hash": chunk.content_hash,
            "embedding_content_hash": chunk.embedding_content_hash,
            "index": chunk.chunk_index,
            "sequence": chunk.sequence,
        }
        for chunk in chunks
    ]
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _embedding_build(session: Session, version: DocumentVersion, index_result: PublishedIndexResult, chunk_count: int) -> EmbeddingBuild:
    if version.embedding_profile_id is None:
        raise AppError("embedding_profile_required", "Embedding profile is required before publish", status_code=409)
    build = session.scalar(select(EmbeddingBuild).where(EmbeddingBuild.document_version_id == version.id, EmbeddingBuild.embedding_profile_id == version.embedding_profile_id).order_by(desc(EmbeddingBuild.build_revision)).limit(1))
    if build is None:
        build = EmbeddingBuild(project_id=version.project_id, document_id=version.document_id, document_version_id=version.id, embedding_profile_id=version.embedding_profile_id, build_revision=1, status="published", chunk_count=chunk_count, index_name=index_result.index_name, checksum=index_result.checksum)
        session.add(build)
        session.flush()
    else:
        build.status = "published"
        build.chunk_count = chunk_count
        build.index_name = index_result.index_name
        build.checksum = index_result.checksum
    return build


@dataclass(frozen=True)
class ReviewRoute:
    """CHG-467 REVROUTE467-002: how the manager stage of one submission is handled."""
    mode: str  # manager | project_owner_fallback | unavailable (CHG-480: no delegate mode)
    reviewer_id: UUID | None
    original_manager_id: UUID | None
    reason: str | None
    owner_ids: tuple[UUID, ...] = ()


def _user_active(user: User | None) -> bool:
    return user is not None and user.is_active and user.directory_enabled and not user.locally_disabled


def resolve_review_route(session: Session, submitter_id: UUID, project_id: UUID) -> ReviewRoute:
    """Single implementation for the submission preview and the submission itself (REVROUTE467-002..004)."""
    from app.domain.system_parameter_store import approval_owner_fallback_enabled

    submitter = session.get(User, submitter_id)
    manager_id = submitter.manager_user_id if submitter else None
    manager = session.get(User, manager_id) if manager_id else None
    reason: str | None
    if manager is None:
        reason = "manager_missing"
    elif not _user_active(manager):
        reason = "manager_inactive"
    else:
        # CHG-480 DELEG480-003: only the manager reviews the manager stage; a delegate the manager once set is never used.
        if manager.id != submitter_id and eligible_manager_reviewer(session, manager.id, project_id):
            # SELFREV471-003: the Owner stage needs a Project Owner other than the submitter, or nobody could finish it.
            if not other_owner_ids(session, submitter_id, project_id):
                return ReviewRoute("unavailable", None, manager.id, "no_other_project_owner")
            return ReviewRoute("manager", manager.id, manager.id, None)
        reason = "manager_not_eligible"
    original = manager.id if manager is not None else None
    if not approval_owner_fallback_enabled(session):
        return ReviewRoute("unavailable", None, original, reason)
    owner_ids = other_owner_ids(session, submitter_id, project_id)
    if not owner_ids:
        return ReviewRoute("unavailable", None, original, "no_other_project_owner")
    return ReviewRoute("project_owner_fallback", None, original, reason, owner_ids)


def _delegated_from(task: ApprovalTask, actor_user_id: UUID) -> UUID | None:
    original = task.original_manager_user_id
    return original if task.review_stage == MANAGER_REVIEW and original is not None and actor_user_id != original else None


def _ensure_pending_task(task: ApprovalTask, lock_version: int) -> None:
    if task.status != "pending":
        raise AppError("approval_task_not_pending", "Approval task is no longer pending", status_code=409)
    if task.lock_version != lock_version:
        raise AppError("stale_approval_task", "Approval task was changed by another request", status_code=409)


def _approval_request(session: Session, request_id: UUID) -> ApprovalRequest:
    request = session.get(ApprovalRequest, request_id)
    if request is None:
        raise AppError("approval_request_not_found", "Approval request was not found", status_code=404)
    return request


def _version(session: Session, version_id: UUID) -> DocumentVersion:
    version = session.get(DocumentVersion, version_id)
    if version is None:
        raise AppError("document_version_not_found", "Document version was not found", status_code=404)
    return version


def restore_cancelled_review_pipeline(session: Session, approval: ApprovalRequest, version: DocumentVersion) -> bool:
    """Restore complete work only when this cancellation owns the waiting run."""
    from app.domain.content_pipeline_evidence import current_pipeline, UPDATE_STEPS, update_submission_state
    from app.domain.extraction_pipeline import AUTO_EXTRACTION_STEPS, REVIEW_AND_PUBLICATION_STEPS, _graph_preview_artifact
    from app.domain.submission_evidence import build_submission_evidence

    if (approval.status != "cancelled" or approval.cancelled_at is None
            or version.status != "submission_ready" or version.published_at is not None
            or version.id != approval.document_version_id or version.project_id != approval.project_id
            or version.document_id != approval.document_id):
        return False
    latest = session.scalar(select(ApprovalRequest.id).where(
        ApprovalRequest.document_version_id == version.id
    ).order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id.desc()).limit(1))
    if latest != approval.id or session.scalar(select(ApprovalRequest.id).where(
            ApprovalRequest.document_version_id == version.id, ApprovalRequest.id != approval.id,
            ApprovalRequest.status.in_(("pending_manager_review", "pending_owner_review", "approved", "published")))):
        return False
    project = session.get(Project, approval.project_id)
    document = session.get(Document, approval.document_id)
    if (project is None or project.status != "active" or document is None or document.is_deleted
            or document.project_id != project.id):
        return False
    pipeline = current_pipeline(session, version.id, project_id=project.id, document_id=document.id)
    if pipeline is None:
        return False
    pipeline = session.scalar(select(PipelineRun).where(PipelineRun.id == pipeline.id).with_for_update())
    if (pipeline.status != "waiting_action" or pipeline.current_step_name not in {MANAGER_REVIEW, OWNER_REVIEW}
            or pipeline.project_generation != project.work_generation):
        return False
    evidence = session.scalar(select(ApprovalEvidenceManifest).where(
        ApprovalEvidenceManifest.approval_request_id == approval.id))
    manifest = evidence.manifest if evidence and isinstance(evidence.manifest, dict) else {}
    expected_scope = {"project": project.id, "document": document.id, "version": version.id, "pipeline": pipeline.id}
    if (not evidence or evidence.manifest_hash != approval.evidence_revision
            or sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest() != evidence.manifest_hash
            or any(not isinstance(manifest.get(key), dict) or manifest[key].get("id") != str(value)
                   for key, value in expected_scope.items())):
        return False
    steps = list(session.scalars(select(PipelineRunStep).where(PipelineRunStep.run_id == pipeline.id)))
    if any(step.claim_token is not None or step.lease_expires_at is not None for step in steps):
        return False
    if pipeline.run_type == "document_content_update":
        ready, _ = update_submission_state(session, project, document, version, pipeline, steps)
        if not ready:
            return False
        restored_status, restored_step = "completed", UPDATE_STEPS[-1]
    elif pipeline.run_type == "document_extraction":
        statuses = {step.step_name: step.status for step in steps}
        if any(statuses.get(name) != "completed" for name in AUTO_EXTRACTION_STEPS):
            return False
        restored_status, restored_step = "submission_ready", "prepare_submission"
    else:
        return False

    # Artifact validation may refuse. Keep the cancellation, but roll back every
    # tentative readiness/preview change rather than certifying incomplete work.
    try:
        with session.begin_nested() as savepoint:
            pipeline.status = restored_status
            pipeline.progress_percent = 100
            pipeline.current_step_name = restored_step
            pipeline.current_waiting_role = None
            pipeline.current_action_url = None
            pipeline.estimated_remaining_seconds = None
            pipeline.error_message = None
            for step in steps:
                if step.step_name in REVIEW_AND_PUBLICATION_STEPS:
                    step.status = "pending"
                    step.progress_percent = 0
                    step.progress_message = None
                    step.error_message = None
                    step.started_at = None
                    step.completed_at = None
            chunks = list(session.scalars(select(Chunk).where(
                Chunk.document_version_id == version.id, Chunk.status == "active").order_by(Chunk.chunk_index, Chunk.id)))
            version.chunk_strategy = {**(version.chunk_strategy or {}),
                "graph_preview": _graph_preview_artifact(session, project, document, version, chunks)}
            session.flush()
            if not build_submission_evidence(session, project=project, document=document, version=version).next_stage_allowed:
                savepoint.rollback()
                return False
    except AppError:
        return False
    return True


def _mark_pipeline_waiting(session: Session, version_id: UUID, step_name: str, waiting_role: str) -> None:
    pipeline = _pipeline_for_version(session, version_id)
    if pipeline is None:
        return
    pipeline.status = "waiting_action"
    pipeline.current_step_name = step_name
    pipeline.current_waiting_role = waiting_role
    pipeline.current_action_url = f"/approve/{pipeline.id}" if step_name in {MANAGER_REVIEW, OWNER_REVIEW} else None
    step = _pipeline_step(session, pipeline.id, step_name)
    if step:
        step.status = "waiting_action"
        step.progress_percent = 0
        step.started_at = None
        step.completed_at = None
        step.error_message = None
        step.progress_message = f"Waiting for {waiting_role}"


def _mark_pipeline_rejected(session: Session, version_id: UUID, step_name: str, message: str) -> None:
    pipeline = _pipeline_for_version(session, version_id)
    if pipeline is None:
        return
    pipeline.status = "review_rejected"
    pipeline.current_step_name = step_name
    pipeline.current_waiting_role = "submitter"
    pipeline.current_action_url = None
    step = _pipeline_step(session, pipeline.id, step_name)
    if step:
        step.status = "review_rejected"
        step.progress_percent = 100
        step.completed_at = datetime.now(UTC)
        step.progress_message = message
        step.error_message = None


def _start_pipeline_step(session: Session, version_id: UUID, step_name: str, message: str) -> None:
    pipeline = _pipeline_for_version(session, version_id)
    if pipeline is None:
        return
    pipeline.status = "running"
    pipeline.current_step_name = step_name
    pipeline.current_waiting_role = None
    pipeline.current_action_url = None
    pipeline.completed_at = None
    step = _pipeline_step(session, pipeline.id, step_name)
    if step:
        step.status = "running"
        step.progress_percent = 10
        step.started_at = datetime.now(UTC)
        step.completed_at = None
        step.error_message = None
        step.progress_message = message


def _complete_pipeline_step(session: Session, version_id: UUID, step_name: str, message: str) -> None:
    pipeline = _pipeline_for_version(session, version_id)
    if pipeline is None:
        return
    step = _pipeline_step(session, pipeline.id, step_name)
    if step:
        step.status = "completed"
        step.progress_percent = 100
        step.completed_at = datetime.now(UTC)
        step.error_message = None
        step.progress_message = message


def _fail_pipeline_step(session: Session, version_id: UUID, step_name: str, message: str) -> None:
    pipeline = _pipeline_for_version(session, version_id)
    if pipeline is None:
        return
    pipeline.status = "failed"
    pipeline.current_step_name = step_name
    pipeline.error_message = message
    pipeline.current_waiting_role = None
    pipeline.current_action_url = None
    step = _pipeline_step(session, pipeline.id, step_name)
    if step:
        step.status = "failed"
        step.completed_at = datetime.now(UTC)
        step.error_message = message
        step.progress_message = message


def _pipeline_for_version(session: Session, version_id: UUID) -> PipelineRun | None:
    from app.domain.content_pipeline_evidence import current_pipeline
    return current_pipeline(session, version_id)


def _pipeline_step(session: Session, pipeline_id: UUID, step_name: str) -> PipelineRunStep | None:
    step = session.scalar(select(PipelineRunStep).where(PipelineRunStep.run_id == pipeline_id, PipelineRunStep.step_name == step_name))
    if step is None:
        pipeline = session.get(PipelineRun, pipeline_id)
        from app.domain.extraction_pipeline import REVIEW_AND_PUBLICATION_STEPS
        if pipeline is not None and pipeline.run_type == "document_content_update" and step_name in REVIEW_AND_PUBLICATION_STEPS:
            step = PipelineRunStep(run_id=pipeline_id, step_name=step_name, status="pending", progress_percent=0,
                retry_count=0)
            session.add(step)
            session.flush()
    return step


def _complete_pipeline_publication(session: Session, version_id: UUID) -> None:
    pipeline = _pipeline_for_version(session, version_id)
    if not pipeline:
        return
    pipeline.status = "completed"
    pipeline.progress_percent = 100
    pipeline.current_step_name = GRAPH_SYNC_STAGE
    pipeline.current_waiting_role = None
    pipeline.current_action_url = None
    pipeline.completed_at = datetime.now(UTC)
    for name in (PUBLISH_STAGE, "production_index", GRAPH_SYNC_STAGE):
        step = _pipeline_step(session, pipeline.id, name)
        if step:
            step.status = "completed"
            step.progress_percent = 100
            step.completed_at = datetime.now(UTC)


def _version_payload(session: Session, version: DocumentVersion, **extra: str) -> dict[str, str]:
    """UIFIX542-003: notifications name the document and version label; readers never see an ID prefix."""
    payload = {"document_version_id": str(version.id), "version_label": version.version_label}
    document = session.get(Document, version.document_id)
    if document is not None and document.title:
        payload["document_title"] = document.title
    payload.update(extra)
    return payload


def _notify(session: Session, recipient_user_id: UUID | None, project_id: UUID | None, notification_type: str, title: str, message: str, payload: dict[str, str]) -> None:
    if recipient_user_id is None:
        return
    target_id = payload.get("document_version_id") or payload.get("approval_task_id") or payload.get("manifest_id") or "unknown"
    business_key = f"review:{target_id}"
    terminal = notification_type in {"review.approved", "review.rejected", "document.published", "document.active_switched"}
    emit_notification_event(
        session,
        project_id=project_id,
        event_type=notification_type,
        business_key=business_key,
        recipient_user_ids=[recipient_user_id],
        severity="info",
        title=title,
        message=message,
        action_type="review",
        action_payload=payload,
        terminal=terminal,
    )
