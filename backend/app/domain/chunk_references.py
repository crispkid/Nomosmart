"""CHG-442 REF442-001..005: textual references from chunks to other documents of the same project.

Rules only (DD442-01, no Chat LLM): titles in 《…》 and regulation names after 依／依據／依照／
參照／參考／詳見／請見／比照／準用. A reference resolves when its normalized name equals the
normalized name of exactly one other live document of the project; failing that, when exactly
one such document name contains it or is contained in it (at least 4 characters). Several
candidates keep it unresolved (DD442-08). These rows are unrelated to `DocumentReference`
(cross-project linked documents).
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, func, literal, or_, select

from app.db.models import Chunk, ChunkReference, Document, DocumentVersion

DOC_KINDS = "辦法|規定|規則|準則|手冊|要點|細則|制度|政策|章程|條例|守則|須知|規範|程序書|作業說明|程序"
_NAME = rf"[《「〈]?([^，。；、：\s《》「」〈〉()（）]{{2,30}}?(?:{DOC_KINDS}))[》」〉]?"
PATTERNS = (
    re.compile(r"《([^》\n]{2,60})》"),
    re.compile(rf"依(?:據|照)?\s*{_NAME}"),
    re.compile(rf"(?:參照|參考|詳見|請見|比照|準用)\s*{_NAME}"),
)
# CHG-446 SUPER446-002: "this document supersedes X". The quoted name may contain brackets and years.
_QUOTED = r"[「《]([^」》\n]{2,60})[」》]"
SUPERSEDE_PATTERNS = (
    re.compile(rf"原{_QUOTED}[^。；\n]{{0,12}}?(?:廢止|停止適用|不再適用)"),
    re.compile(rf"(?:取代|替代)(?:原)?{_QUOTED}"),
    re.compile(rf"{_QUOTED}[^。；\n]{{0,12}}?(?:廢止|停止適用|不再適用)"),
)
_EXTENSION = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|txt|md|markdown|html?|csv)$", re.I)
MIN_CONTAINMENT_LENGTH = 4
MAX_RAW_LENGTH = 500


@dataclass(frozen=True)
class FoundReference:
    raw_text: str
    start: int
    end: int
    key: str
    relation: str = "references"


def reference_key(name: str) -> str:
    value = unicodedata.normalize("NFKC", name or "").strip()
    value = _EXTENSION.sub("", value).strip("《》「」〈〉 ")
    return re.sub(r"\s+", "", value).lower()


def find_references(text: str) -> list[FoundReference]:
    """Each text span yields at most one reference; 依《員工手冊》 counts once. A span that states a supersede
    (CHG-446) is recorded as `supersedes`, never also as a reference."""
    found: list[FoundReference] = []
    taken: list[tuple[int, int]] = []
    for relation, pattern in [*(("supersedes", item) for item in SUPERSEDE_PATTERNS), *(("references", item) for item in PATTERNS)]:
        for match in pattern.finditer(text or ""):
            start, end = match.span(1)
            if any(start < t_end and t_start < end for t_start, t_end in taken):
                continue
            key = reference_key(match.group(1))
            if len(key) < 2:
                continue
            taken.append((start, end))
            found.append(FoundReference(match.group(1)[:MAX_RAW_LENGTH], start, end, key[:MAX_RAW_LENGTH], relation))
    return sorted(found, key=lambda item: item.start)


def project_name_index(session, project_id: UUID) -> dict[str, list[UUID]]:
    index: dict[str, list[UUID]] = {}
    for doc_id, title in session.execute(select(Document.id, Document.title).where(
            Document.project_id == project_id, Document.is_deleted.is_(False))):
        index.setdefault(reference_key(title), []).append(doc_id)
    return index


def resolve_key(index: dict[str, list[UUID]], key: str, source_document_id: UUID) -> UUID | None:
    exact = [doc for doc in index.get(key, []) if doc != source_document_id]
    if exact:
        return exact[0] if len(exact) == 1 else None
    if len(key) < MIN_CONTAINMENT_LENGTH:
        return None
    partial = {doc for name, docs in index.items() if len(name) >= MIN_CONTAINMENT_LENGTH and (key in name or name in key)
               for doc in docs if doc != source_document_id}
    return next(iter(partial)) if len(partial) == 1 else None


def _add_rule_references(session, version: DocumentVersion, chunk: Chunk, index: dict[str, list[UUID]],
                         actor_user_id: UUID | None, now: datetime) -> tuple[int, int]:
    added = resolved = 0
    for item in find_references(chunk.content):
        target = resolve_key(index, item.key, version.document_id)
        session.add(ChunkReference(
            id=uuid4(), project_id=version.project_id, document_id=version.document_id, document_version_id=version.id,
            chunk_id=chunk.id, raw_text=item.raw_text, start_offset=item.start, end_offset=item.end,
            normalized_name=item.key, status="resolved" if target else "unresolved", target_document_id=target,
            source="rule", relation_type=item.relation, is_deleted=False, created_by=actor_user_id, updated_by=actor_user_id, lock_version=1,
            created_at=now, updated_at=now))
        added += 1
        resolved += target is not None
    return added, resolved


def extract_version_references(session, version: DocumentVersion, *, actor_user_id: UUID | None = None) -> dict[str, int]:
    """Extraction step: add rule references for active chunks that have none yet. Existing rows (manual
    or removed ones included) are left untouched so human corrections survive re-runs."""
    chunks = session.scalars(select(Chunk).where(Chunk.document_version_id == version.id, Chunk.status == "active")).all()
    handled = set(session.scalars(select(ChunkReference.chunk_id).where(ChunkReference.document_version_id == version.id)).all())
    index = project_name_index(session, version.project_id)
    now = datetime.now(UTC)
    added = resolved = 0
    for chunk in chunks:
        if chunk.id not in handled:
            counts = _add_rule_references(session, version, chunk, index, actor_user_id, now)
            added, resolved = added + counts[0], resolved + counts[1]
    session.flush()
    return {"chunks": len(chunks), "added": added, "resolved": resolved}


def carry_chunk_references_batch(session, version: DocumentVersion, pairs: list[tuple[Chunk, Chunk | None]]) -> None:
    """Content update: a chunk whose text is unchanged keeps its references, manual and removed ones
    included; a changed chunk is read again by the rules.

    CONTENT538-001: several (chunk, original) pairs with a fixed number of queries. A chunk that already has
    reference rows is left alone; the project's name index is loaded once, and only when a chunk needs the rules."""
    if not pairs:
        return
    existing = set(session.scalars(select(ChunkReference.chunk_id).where(
        ChunkReference.chunk_id.in_([chunk.id for chunk, _ in pairs])).distinct()))
    copies = {original.id for chunk, original in pairs
              if chunk.id not in existing and original is not None and original.content == chunk.content}
    rows_by_original: dict[UUID, list[ChunkReference]] = {}
    if copies:
        for row in session.scalars(select(ChunkReference).where(ChunkReference.chunk_id.in_(copies))).all():
            rows_by_original.setdefault(row.chunk_id, []).append(row)
    now = datetime.now(UTC)
    index = None
    for chunk, original in pairs:
        if chunk.id in existing:
            continue
        if original is not None and original.content == chunk.content:
            for row in rows_by_original.get(original.id, []):
                session.add(ChunkReference(
                    id=uuid4(), project_id=version.project_id, document_id=version.document_id, document_version_id=version.id,
                    chunk_id=chunk.id, raw_text=row.raw_text, start_offset=row.start_offset, end_offset=row.end_offset,
                    normalized_name=row.normalized_name, status=row.status, target_document_id=row.target_document_id,
                    source=row.source, relation_type=row.relation_type, is_deleted=row.is_deleted, created_by=row.created_by,
                    updated_by=row.updated_by, lock_version=1, created_at=row.created_at, updated_at=now))
            continue
        if index is None:
            index = project_name_index(session, version.project_id)
        _add_rule_references(session, version, chunk, index, None, now)


def backfill_supersedes(session, version: DocumentVersion) -> int:
    """SUPER446-007: add supersede rows the rules find on active chunks that do not have them yet (any state,
    removed ones included, so human corrections are kept). Existing reference rows are not changed."""
    index = project_name_index(session, version.project_id)
    now = datetime.now(UTC)
    added = 0
    for chunk in session.scalars(select(Chunk).where(Chunk.document_version_id == version.id, Chunk.status == "active")).all():
        known = set(session.scalars(select(ChunkReference.normalized_name).where(
            ChunkReference.chunk_id == chunk.id, ChunkReference.relation_type == "supersedes")).all())
        for item in find_references(chunk.content):
            if item.relation != "supersedes" or item.key in known:
                continue
            target = resolve_key(index, item.key, version.document_id)
            session.add(ChunkReference(
                id=uuid4(), project_id=version.project_id, document_id=version.document_id, document_version_id=version.id,
                chunk_id=chunk.id, raw_text=item.raw_text, start_offset=item.start, end_offset=item.end,
                normalized_name=item.key, status="resolved" if target else "unresolved", target_document_id=target,
                source="rule", relation_type="supersedes", is_deleted=False, lock_version=1, created_at=now, updated_at=now))
            known.add(item.key)
            added += 1
    session.flush()
    return added


def resolve_pending_references(session, project_id: UUID) -> int:
    """REF442-005 / REN442-003: retry every unresolved reference of a project (deployment backfill)."""
    return _resolve_pending(session, project_id, None)[0]


def resolve_pending_for(session, project_id: UUID, names: Iterable[str]) -> tuple[int, set[UUID]]:
    """CHG-607 REFSYNC607-002: retry only the unresolved references a change of these document names can resolve.

    A reference can only change when its key equals one of the names, or (both at least MIN_CONTAINMENT_LENGTH long)
    one contains the other; `resolve_key` decides exactly as before, but only these rows are read and locked.
    Returns the number resolved and the source documents whose references changed.
    """
    keys = sorted({reference_key(name) for name in names if name and reference_key(name)})
    if not keys:
        return 0, set()
    return _resolve_pending(session, project_id, keys)


def _resolve_pending(session, project_id: UUID, keys: list[str] | None) -> tuple[int, set[UUID]]:
    session.flush()  # a pending rename or publish must be visible to the name index and the candidate filter
    query = select(ChunkReference).where(ChunkReference.project_id == project_id, ChunkReference.status == "unresolved",
                                         ChunkReference.is_deleted.is_(False))
    if keys is not None:
        name = ChunkReference.normalized_name
        matches = []
        for key in keys:
            matches.append(name == key)
            if len(key) >= MIN_CONTAINMENT_LENGTH:
                matches.append(and_(func.length(name) >= MIN_CONTAINMENT_LENGTH,
                                    or_(func.strpos(name, key) > 0, func.strpos(literal(key), name) > 0)))
        candidate_ids = list(session.scalars(select(ChunkReference.id).where(
            ChunkReference.project_id == project_id, ChunkReference.status == "unresolved",
            ChunkReference.is_deleted.is_(False), or_(*matches)).order_by(ChunkReference.id)))
        if not candidate_ids:
            return 0, set()
        query = query.where(ChunkReference.id.in_(candidate_ids))
    rows = session.scalars(query.order_by(ChunkReference.id).with_for_update()).all()
    if not rows:
        return 0, set()
    index = project_name_index(session, project_id)
    now = datetime.now(UTC)
    count = 0
    sources: set[UUID] = set()
    for row in rows:
        target = resolve_key(index, row.normalized_name, row.document_id)
        if target is not None:
            row.status, row.target_document_id, row.updated_at = "resolved", target, now
            row.lock_version += 1
            count += 1
            sources.add(row.document_id)
    session.flush()
    return count, sources


def release_deleted_target(session, project_id: UUID, document_id: UUID | None = None, *, keys_out: set[str] | None = None) -> int:
    """CHG-447 RELINK447-001/003: resolved references and supersedes (rule or manual) whose target document is
    deleted go back to `unresolved`; the raw text and normalized name stay, so `resolve_pending_references` can
    map them to another document. `document_id` limits this to one target; without it every deleted target of
    the project is released. External, unresolved and removed rows are unchanged."""
    session.flush()  # the pending lifecycle change must be visible to the query
    query = select(ChunkReference).join(Document, Document.id == ChunkReference.target_document_id).where(
        ChunkReference.project_id == project_id, ChunkReference.status == "resolved",
        ChunkReference.is_deleted.is_(False), Document.is_deleted.is_(True))
    if document_id is not None:
        query = query.where(ChunkReference.target_document_id == document_id)
    rows = session.scalars(query.with_for_update(of=ChunkReference)).all()
    now = datetime.now(UTC)
    for row in rows:
        row.status, row.target_document_id, row.updated_at = "unresolved", None, now
        row.lock_version += 1
        if keys_out is not None:
            keys_out.add(row.normalized_name)  # CHG-607: released rows are retried with the changed names
    session.flush()
    return len(rows)


def version_reference_rows(session, version_id: UUID, *, include_removed: bool = False) -> list[tuple[ChunkReference, int, str | None]]:
    """References on active chunks, ordered by chunk and position, with the target document's name."""
    query = (select(ChunkReference, Chunk.chunk_index, Document.title)
             .join(Chunk, Chunk.id == ChunkReference.chunk_id)
             .outerjoin(Document, Document.id == ChunkReference.target_document_id)
             .where(ChunkReference.document_version_id == version_id, Chunk.status == "active"))
    if not include_removed:
        query = query.where(ChunkReference.is_deleted.is_(False))
    return list(session.execute(query.order_by(Chunk.chunk_index, ChunkReference.start_offset, ChunkReference.created_at)).all())


def reference_summary(session, version_id: UUID) -> dict[str, int]:
    counts = {"total": 0, "resolved": 0, "unresolved": 0, "external": 0}
    for row, _index, _title in version_reference_rows(session, version_id):
        counts["total"] += 1
        counts[row.status] += 1
    return counts


def require_target_document(session, project_id: UUID, source_document_id: UUID, target_id: UUID) -> Document:
    from app.core.errors import AppError
    target = session.get(Document, target_id)
    if target is None or target.project_id != project_id or target.is_deleted:
        raise AppError("chunk_reference_target_not_found", "Referenced document was not found in this project", status_code=404)
    if target.id == source_document_id:
        raise AppError("chunk_reference_self", "A document cannot reference itself", status_code=422)
    return target


def superseded_by_map(session, document_ids: list[UUID]) -> dict[UUID, list[tuple[UUID, str]]]:
    """SUPER446-006: for each document, the published documents that supersede it (resolved, not removed)."""
    if not document_ids:
        return {}
    source = Document.__table__.alias("source_document")
    rows = session.execute(
        select(ChunkReference.target_document_id, source.c.id, source.c.title)
        .join(Chunk, Chunk.id == ChunkReference.chunk_id)
        .join(DocumentVersion, DocumentVersion.id == ChunkReference.document_version_id)
        .join(source, source.c.id == ChunkReference.document_id)
        .where(ChunkReference.relation_type == "supersedes", ChunkReference.status == "resolved", ChunkReference.is_deleted.is_(False),
               Chunk.status == "active", DocumentVersion.status == "active", DocumentVersion.published_at.is_not(None),
               source.c.is_deleted.is_(False), ChunkReference.target_document_id.in_(document_ids))).all()
    result: dict[UUID, list[tuple[UUID, str]]] = {}
    for target, source_id, title in rows:
        if (source_id, title) not in result.setdefault(target, []):
            result[target].append((source_id, title))
    return result
