"""Document names in OpenSearch for question routing and reference name matching (CHG-613, B-231).

One shared index, ``{prefix}-document-titles``, holds one entry per document: project, title (Chinese bigrams), the
reference key of `chunk_references.reference_key` (exact value and bigrams), whether a published version serves it,
whether it is deleted, and its source type.

- TITLEIDX613-001: ``drain`` writes queued documents (``document_title_sync``, V092) to the index. The row's
  ``queued_at`` is the external version, so an older write never replaces a newer one; a document that no longer
  exists is deleted with its version. A row leaves the queue only when the index holds that version.
- TITLEROUTE613-001: ``shortlist`` picks routing titles: names quoted in the question first, then by similarity.
- TITLERES613-001: ``ProjectNames`` resolves reference names with the rules of CHG-442. Candidates come from the
  index and from the queue (documents the index has not received yet, including changes in this transaction); every
  candidate is checked against the document's current name in PostgreSQL (D613-02).
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import UUID

from sqlalchemy import delete, select, tuple_

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import ActiveVersionManifest, Document, DocumentTitleSync, DocumentVersion
from app.integrations import opensearch_client

logger = logging.getLogger("nomosmart.document_titles")

INDEX_SUFFIX = "document-titles"
BATCH = 500
DRAIN_SECONDS = 8.0  # D613-05: within the 10-second default tick
CANDIDATES = 50  # D613-04: more hits than this that do not settle the match leave the reference unresolved
MAX_SUBSTRING_KEY = 200  # D613-04: longer keys are matched only by "a name contains the key"
SEARCH_TIMEOUT = 5.0
ERRORS = opensearch_client.OpenSearchErrors(
    ("document_title_index_failed", "Document title index operation failed", 502),
    ("document_title_index_unavailable", "Document title index is unavailable", 503),
)
_QUOTED = re.compile(r"[《「〈“\"]([^》」〉”\"\n]{2,60})[》」〉”\"]")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def index_name(settings: Settings) -> str:
    return f"{settings.opensearch_index_prefix}-{INDEX_SUFFIX}"


def _url(settings: Settings, path: str) -> str:
    return f"{settings.opensearch_url.rstrip('/')}{path}"


def _definition(settings: Settings) -> dict:
    from app.domain.index_replicas import index_replica_count

    return {
        "settings": {
            "index": {"number_of_shards": int(settings.opensearch_index_shards), "number_of_replicas": index_replica_count(settings)},
            "analysis": {
                "tokenizer": {"title_bigram": {"type": "ngram", "min_gram": 2, "max_gram": 2}},
                "analyzer": {"title_bigram": {"type": "custom", "tokenizer": "title_bigram", "filter": ["lowercase"]}},
            },
        },
        "mappings": {
            "dynamic": "strict",
            "properties": {
                "project_id": {"type": "keyword"},
                "document_id": {"type": "keyword"},
                "title": {"type": "text", "analyzer": "title_bigram"},
                "reference_key": {"type": "keyword", "fields": {"grams": {"type": "text", "analyzer": "title_bigram"}}},
                "published": {"type": "boolean"},
                "deleted": {"type": "boolean"},
                "source_type": {"type": "keyword"},
            },
        },
    }


def ensure_index(settings: Settings) -> None:
    """Create the index with its mapping when it does not exist (a bulk write must never create it dynamically)."""
    name = index_name(settings)
    if _exists(settings, name):
        return
    try:
        opensearch_client.request(settings, "PUT", _url(settings, f"/{name}"), json.dumps(_definition(settings)).encode("utf-8"),
                                  errors=ERRORS, timeout=30)
    except AppError:
        if not _exists(settings, name):  # another worker may have created it first
            raise


def _exists(settings: Settings, name: str) -> bool:
    try:
        with opensearch_client.open_request(settings, "HEAD", _url(settings, f"/{name}"), timeout=SEARCH_TIMEOUT):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise AppError(*ERRORS.failed[:2], status_code=ERRORS.failed[2]) from exc
    except OSError as exc:
        raise AppError(*ERRORS.unavailable[:2], status_code=ERRORS.unavailable[2]) from exc


def _version(queued_at: datetime) -> int:
    return (queued_at - _EPOCH) // timedelta(microseconds=1)


def entry(document, published: bool) -> dict:
    from app.domain.chunk_references import reference_key

    return {"project_id": str(document.project_id), "document_id": str(document.id), "title": document.title,
            "reference_key": reference_key(document.title), "published": published, "deleted": bool(document.is_deleted),
            "source_type": document.source_type}


def drain(session_factory, settings: Settings | None = None, *, budget_seconds: float = DRAIN_SECONDS, batch: int = BATCH) -> dict[str, int]:
    """Write queued documents to the index in batches until the queue is empty or the time budget is spent.

    OpenSearch errors propagate as AppError and leave the queue as it was (the next tick tries again)."""
    settings = settings or get_settings()
    started = monotonic()
    counts = {"written": 0, "deleted": 0, "kept": 0}
    ensured = False
    while monotonic() - started < budget_seconds:
        with session_factory() as session:
            queued = session.execute(select(DocumentTitleSync.document_id, DocumentTitleSync.queued_at)
                                     .order_by(DocumentTitleSync.queued_at).limit(batch)).all()
            if not queued:
                break
            ids = [row.document_id for row in queued]
            documents = {row.id: row for row in session.execute(select(
                Document.id, Document.project_id, Document.title, Document.is_deleted, Document.source_type).where(Document.id.in_(ids)))}
            published = set(session.scalars(
                select(ActiveVersionManifest.document_id)
                .join(Document, Document.id == ActiveVersionManifest.document_id)
                .join(DocumentVersion, DocumentVersion.id == ActiveVersionManifest.document_version_id)
                .where(ActiveVersionManifest.document_id.in_(ids), ActiveVersionManifest.project_id == Document.project_id,
                       DocumentVersion.project_id == Document.project_id, DocumentVersion.document_id == Document.id,
                       Document.is_deleted.is_(False), Document.status == "active", DocumentVersion.status == "active")))
        if not ensured:
            ensure_index(settings)
            ensured = True
        name = index_name(settings)
        lines: list[str] = []
        for row in queued:
            meta = {"_index": name, "_id": str(row.document_id), "version": _version(row.queued_at), "version_type": "external"}
            document = documents.get(row.document_id)
            if document is None:
                lines.append(json.dumps({"delete": meta}))
            else:
                lines.append(json.dumps({"index": meta}))
                lines.append(json.dumps(entry(document, document.id in published), ensure_ascii=False))
        result = opensearch_client.request(settings, "POST", _url(settings, "/_bulk?refresh=wait_for"),
                                           ("\n".join(lines) + "\n").encode("utf-8"), errors=ERRORS,
                                           content_type="application/x-ndjson", read_json=True, timeout=60)
        done = []
        for row, item in zip(queued, (result or {}).get("items") or [], strict=False):
            action, outcome = next(iter(item.items()))
            status = int(outcome.get("status") or 0)
            # 409: the index already holds a newer version; 404 on delete: nothing to remove.
            if 200 <= status < 300 or status == 409 or (action == "delete" and status == 404):
                done.append((row.document_id, row.queued_at))
                counts["deleted" if action == "delete" else "written"] += 1
            else:
                counts["kept"] += 1
                logger.warning("document_title_index_item_failed", extra={"status": status, "action": action})
        if done:
            with session_factory.begin() as session:
                # A row queued again while this batch was written has a newer queued_at and stays.
                session.execute(delete(DocumentTitleSync).where(
                    tuple_(DocumentTitleSync.document_id, DocumentTitleSync.queued_at).in_(done)))
        if len(done) < len(queued):
            break  # failed items are retried on the next tick, not in a tight loop
    return counts


def _search(settings: Settings, query: dict, size: int, *, source: bool = False) -> tuple[list[dict], int]:
    body = {"size": size, "track_total_hits": CANDIDATES + 1, "_source": ["title"] if source else False, "query": query}
    result = opensearch_client.request(settings, "POST", _url(settings, f"/{index_name(settings)}/_search"),
                                       json.dumps(body, ensure_ascii=False).encode("utf-8"), errors=ERRORS,
                                       allow_missing=True, read_json=True, timeout=SEARCH_TIMEOUT)
    if not isinstance(result, dict):  # the index does not exist yet: every document is still queued
        return [], 0
    hits = (result.get("hits") or {})
    total = hits.get("total") or {}
    return list(hits.get("hits") or []), int(total.get("value", 0) if isinstance(total, dict) else total or 0)


def quoted_keys(question: str) -> list[str]:
    from app.domain.chunk_references import reference_key

    return [key for key in dict.fromkeys(reference_key(name) for name in _QUOTED.findall(question or "")) if len(key) >= 2]


def shortlist(settings: Settings, project_id: UUID, question: str, limit: int, *,
              scope_document_ids: set[UUID] | None = None) -> list[tuple[UUID, str, bool]]:
    """Up to `limit` published, live documents for routing as (document id, title, quoted): documents whose reference key
    equals a name quoted in the question first, then by bigram similarity to the question. `scope_document_ids` narrows
    the search to an explicit scope. AppError when the index cannot be queried."""
    filters: list[dict] = [{"term": {"project_id": str(project_id)}}, {"term": {"published": True}}, {"term": {"deleted": False}}]
    if scope_document_ids is not None:
        filters.append({"terms": {"document_id": sorted(str(item) for item in scope_document_ids)}})
    picked: dict[UUID, tuple[UUID, str, bool]] = {}
    keys = quoted_keys(question)
    if keys:
        hits, _total = _search(settings, {"bool": {"filter": [*filters, {"terms": {"reference_key": keys}}]}}, limit, source=True)
        for hit in hits:
            picked.setdefault(UUID(hit["_id"]), (UUID(hit["_id"]), str((hit.get("_source") or {}).get("title") or ""), True))
    if len(picked) < limit and (question or "").strip():
        hits, _total = _search(settings, {"bool": {"filter": filters, "must": [{"match": {"title": question.strip()[:1000]}}]}},
                               limit, source=True)
        for hit in hits:
            if len(picked) >= limit:
                break
            picked.setdefault(UUID(hit["_id"]), (UUID(hit["_id"]), str((hit.get("_source") or {}).get("title") or ""), False))
    return list(picked.values())


def names_containing(settings: Settings, project_id: UUID, text: str, size: int) -> tuple[list[UUID], int]:
    """CHG-621 CHATDOC621-001: published, live documents whose name contains TEXT (at least 2 characters), best match
    first, as (document ids, total matches). The bigram phrase of TEXT matches exactly the names that contain it."""
    filters = [{"term": {"project_id": str(project_id)}}, {"term": {"published": True}}, {"term": {"deleted": False}}]
    hits, total = _search(settings, {"bool": {"filter": filters, "must": [{"match_phrase": {"title": text}}]}}, size)
    return [UUID(hit["_id"]) for hit in hits], total


def queued_names_containing(session, project_id: UUID, text: str, size: int) -> list[UUID]:
    """Live documents of the project waiting in the name queue whose current name contains TEXT (D613-02)."""
    return list(session.scalars(select(Document.id).join(DocumentTitleSync, DocumentTitleSync.document_id == Document.id)
                                .where(DocumentTitleSync.project_id == project_id, Document.project_id == project_id,
                                       Document.is_deleted.is_(False), Document.title.icontains(text, autoescape=True))
                                .order_by(Document.id).limit(size)))


def queued_titles(session, project_id: UUID) -> dict[UUID, str]:
    """Live documents of the project that wait in the queue, with their current title (D613-02)."""
    return dict(session.execute(select(Document.id, Document.title).join(DocumentTitleSync, DocumentTitleSync.document_id == Document.id)
                                .where(DocumentTitleSync.project_id == project_id, Document.project_id == project_id,
                                       Document.is_deleted.is_(False))).all())


def _substrings(key: str, minimum: int) -> list[str]:
    return sorted({key[start:end] for start in range(len(key)) for end in range(start + minimum, len(key) + 1)})


class ProjectNames:
    """Reference name matching for one project (TITLERES613-001); the rules are those of `chunk_references.resolve_key`."""

    def __init__(self, session, project_id: UUID, settings: Settings | None = None) -> None:
        self.session = session
        self.project_id = project_id
        self.settings = settings or get_settings()
        self.failed = False
        self._queued: list[tuple[UUID, str]] | None = None

    def queued(self) -> list[tuple[UUID, str]]:
        if self._queued is None:
            from app.domain.chunk_references import reference_key

            self._queued = [(document_id, reference_key(title)) for document_id, title in queued_titles(self.session, self.project_id).items()]
        return self._queued

    def _verified(self, candidates: set[UUID]) -> dict[UUID, str]:
        """Current reference keys of the candidates that are live documents of this project."""
        from app.domain.chunk_references import reference_key

        if not candidates:
            return {}
        return {document_id: reference_key(title) for document_id, title in self.session.execute(
            select(Document.id, Document.title).where(Document.id.in_(list(candidates)), Document.project_id == self.project_id,
                                                      Document.is_deleted.is_(False)))}

    def _hits(self, clause: dict, source_document_id: UUID) -> tuple[set[UUID], int]:
        hits, total = _search(self.settings, {"bool": {
            "filter": [{"term": {"project_id": str(self.project_id)}}, {"term": {"deleted": False}}, clause],
            "must_not": [{"term": {"document_id": str(source_document_id)}}]}}, CANDIDATES)
        return {UUID(hit["_id"]) for hit in hits}, total

    def resolve(self, key: str, source_document_id: UUID, minimum: int) -> UUID | None:
        if self.failed or not key:
            return None
        try:
            hits, _total = self._hits({"term": {"reference_key": key}}, source_document_id)
            exact = {document_id for document_id, name in self._verified(hits | {d for d, name in self.queued() if name == key}).items()
                     if name == key and document_id != source_document_id}
            if exact:
                return next(iter(exact)) if len(exact) == 1 else None
            if len(key) < minimum:
                return None
            clauses: list[dict] = [{"match_phrase": {"reference_key.grams": key}}]
            if len(key) <= MAX_SUBSTRING_KEY:
                clauses.append({"terms": {"reference_key": _substrings(key, minimum)}})
            hits, total = self._hits({"bool": {"should": clauses, "minimum_should_match": 1}}, source_document_id)
        except AppError:
            # D613-07: the reference stays unresolved; a later rename or publish retries it.
            self.failed = True
            logger.warning("document_title_index_unavailable_for_references", extra={"project_id": str(self.project_id)})
            return None
        queued = {d for d, name in self.queued() if len(name) >= minimum and (key in name or name in key)}
        partial = {document_id for document_id, name in self._verified(hits | queued).items()
                   if document_id != source_document_id and len(name) >= minimum and (key in name or name in key)}
        if total > CANDIDATES and len(partial) < 2:
            return None  # D613-04: unchecked hits remain, so a single match is not proven
        return next(iter(partial)) if len(partial) == 1 else None
