"""CHG-442 REF442-005: `(:Document)-[:REFERENCES]->(:Document)` edges in the formal graph.

PostgreSQL is the source of truth: resolved, not removed references on active chunks of the live version of a
visible document, pointing at another visible document of the same project. They are owned by
`chunk-references-v1`; the version projection read-back (`graph_reconciliation._read`) only matches its own relation
types, so these edges never disturb it.

CHG-607 REFSYNC607-001: a change recomputes only the edges that touch the affected documents (either end) and writes
them to Neo4j and to the PostgreSQL copy `graph_document_relations`, then reads both back. Every other edge of the
project is left as it is, so the cost follows the affected documents' edges, not the size of the project.
"""
from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import bindparam, delete, select, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import Chunk, ChunkReference, Document, GraphDocumentRelation

OWNER = "chunk-references-v1"


# SUPERSEDES edges are synchronized like REFERENCES.
RELATION_LABELS = {"references": "REFERENCES", "supersedes": "SUPERSEDES"}  # CHG-446 SUPER446-004

_EDGES_TOUCHING = text("""
    SELECT cr.document_id AS source, cr.target_document_id AS target, cr.relation_type AS relation,
           count(*) AS count, sm.document_version_id AS source_version_id
    FROM chunk_references cr
    JOIN chunks c ON c.id = cr.chunk_id AND c.status = 'active'
    JOIN active_version_manifests sm ON sm.document_id = cr.document_id AND sm.document_version_id = cr.document_version_id
        AND sm.graph_visible AND sm.index_ready AND sm.project_id = cr.project_id
    JOIN active_version_manifests tm ON tm.document_id = cr.target_document_id
        AND tm.graph_visible AND tm.index_ready AND tm.project_id = cr.project_id
    WHERE cr.project_id = :project_id AND cr.status = 'resolved' AND NOT cr.is_deleted
      AND cr.document_id <> cr.target_document_id AND cr.relation_type IN ('references', 'supersedes')
      AND (cr.document_id = ANY(:ids) OR cr.target_document_id = ANY(:ids))
    GROUP BY cr.document_id, cr.target_document_id, cr.relation_type, sm.document_version_id
""").bindparams(bindparam("ids", type_=ARRAY(PGUUID(as_uuid=True))))


def desired_edges(session, project_id: UUID, document_ids: Iterable[UUID]) -> dict[tuple[str, str, str], dict]:
    """(source, target, relation) -> {count, source_version_id} for the edges touching `document_ids`."""
    ids = sorted(set(document_ids), key=str)
    if not ids:
        return {}
    session.flush()
    return {(str(row.source), str(row.target), row.relation): {"count": int(row.count), "source_version_id": str(row.source_version_id)}
            for row in session.execute(_EDGES_TOUCHING, {"project_id": project_id, "ids": ids})}


def _replace(tx, ids: list[str], edges: list[dict], label: str) -> list[tuple]:
    if label not in RELATION_LABELS.values():
        raise AppError("graph_reference_mismatch", "Unknown relation label", status_code=503)
    tx.run(f"""
        MATCH (s:Document)-[r:{label}]->(t:Document)
        WHERE s.id IN $ids OR t.id IN $ids
        DELETE r
        """, ids=ids).consume()
    if edges:
        tx.run(f"""
            UNWIND $edges AS e
            MATCH (s:Document {{id: e.source}}), (t:Document {{id: e.target}})
            MERGE (s)-[r:{label}]->(t)
            SET r.count = e.count, r.source_version_id = e.source_version_id, r.projection_owner = $owner
            """, edges=edges, owner=OWNER).consume()
    rows = tx.run(f"""
        MATCH (s:Document)-[r:{label}]->(t:Document)
        WHERE s.id IN $ids OR t.id IN $ids
        RETURN s.id AS source, t.id AS target, r.count AS count, r.projection_owner AS owner
        """, ids=ids)
    return sorted((row["source"], row["target"], row["count"], row["owner"]) for row in rows)


def _write_relations(session, project_id: UUID, ids: list[UUID], desired: dict[tuple[str, str, str], dict]) -> None:
    session.execute(delete(GraphDocumentRelation).where(GraphDocumentRelation.project_id == project_id,
        (GraphDocumentRelation.source_document_id.in_(ids)) | (GraphDocumentRelation.target_document_id.in_(ids))))
    rows = [{"project_id": project_id, "source_document_id": UUID(s), "target_document_id": UUID(t), "relation": relation,
             "reference_count": value["count"], "source_version_id": UUID(value["source_version_id"])}
            for (s, t, relation), value in sorted(desired.items())]
    if rows:
        statement = pg_insert(GraphDocumentRelation).values(rows)
        session.execute(statement.on_conflict_do_update(
            index_elements=["source_document_id", "target_document_id", "relation"],
            set_={"reference_count": statement.excluded.reference_count, "source_version_id": statement.excluded.source_version_id,
                  "project_id": statement.excluded.project_id}))
    session.flush()


def sync_reference_edges(session, settings: Settings, project_id: UUID, document_ids: Iterable[UUID],
                         *, batch_size: int = 500) -> int:
    """Recompute, write and verify the REFERENCES and SUPERSEDES edges touching `document_ids`; returns the edge count.

    Documents are handled in batches so one call never sends an unbounded list. The caller's transaction holds the
    PostgreSQL copy; Neo4j is written per batch and read back.
    """
    from app.domain.graph_reconciliation import Neo4jProjectionStore
    ordered = sorted(set(document_ids), key=str)
    total = 0
    for start in range(0, len(ordered), batch_size):
        ids = ordered[start:start + batch_size]
        desired = desired_edges(session, project_id, ids)
        _write_relations(session, project_id, ids, desired)
        id_strings = [str(item) for item in ids]
        for relation, label in RELATION_LABELS.items():
            edges = [{"source": s, "target": t, **value} for (s, t, rel), value in sorted(desired.items()) if rel == relation]
            with Neo4jProjectionStore(settings).connection() as graph:
                written = graph.execute_write(_replace, id_strings, edges, label)
            # Targets without a graph node (not yet synchronized) cannot hold an edge; everything else must match.
            expected = sorted((e["source"], e["target"], e["count"], OWNER) for e in edges)
            if any(row not in expected for row in written) or len(written) > len(expected):
                raise AppError("graph_reference_mismatch", "Reference edges did not match after synchronization", status_code=503)
            total += len(written)
    return total


def visible_document_ids(session, project_id: UUID) -> list[UUID]:
    """Visible documents of a project, for full resynchronization (deployment backfill)."""
    from app.db.models import ActiveVersionManifest
    return list(session.scalars(select(ActiveVersionManifest.document_id).where(
        ActiveVersionManifest.project_id == project_id, ActiveVersionManifest.graph_visible.is_(True),
        ActiveVersionManifest.index_ready.is_(True)).order_by(ActiveVersionManifest.document_id)))


def preview_reference_lines(session, version_ids: list[UUID]) -> list[tuple[str, str, str, str]]:
    """REF442-007 / SUPER446-004: (chunk id, target document id, target title, relation) of resolved references on
    active chunks, for graph previews of versions that are not published yet."""
    if not version_ids:
        return []
    rows = session.execute(
        select(ChunkReference.chunk_id, ChunkReference.target_document_id, Document.title, ChunkReference.relation_type)
        .join(Chunk, Chunk.id == ChunkReference.chunk_id)
        .join(Document, Document.id == ChunkReference.target_document_id)
        .where(ChunkReference.document_version_id.in_(version_ids), ChunkReference.status == "resolved",
               ChunkReference.is_deleted.is_(False), Chunk.status == "active", Document.is_deleted.is_(False))).all()
    return [(str(chunk_id), str(target_id), title, relation) for chunk_id, target_id, title, relation in rows]
