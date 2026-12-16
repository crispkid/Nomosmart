"""CHG-607: the project graph one layer at a time, its exact totals, and the graph state those reads rely on.

Layers (GRAPHLAYER607-001): the visible documents of a project, ordered by the live version's publish time and then
document id, are split into at most GROUP_FANOUT equal groups until a group holds at most LEAF_SIZE documents, which
are then shown themselves. A group id is an opaque token of its first and last sort key; it is checked again against
the project on every read, so a token never widens what a reader may see.

State (GRAPHDATA607-001): `active_version_manifests` carries the live version's publish time, whether the document is
shown in the graph and the version graph's chunk and edge counts; `graph_document_tags` and `graph_project_tag_usage`
hold each visible document's distinct tags and the per-project tag use. `refresh_document_graph` recomputes all of it
for the given documents from PostgreSQL and is called wherever a document's live version or visibility changes.

Totals (GRAPHCOUNT607-001) add these counts up; no chunk or tag row is read when the graph is opened.
"""
from __future__ import annotations

import base64
import binascii
import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, bindparam, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import (ActiveVersionManifest, Document, DocumentVersion, GraphDocumentRelation, GraphDocumentTag,
                           GraphProjectTagUsage, Project)

GROUP_FANOUT = 20  # D607-04
LEAF_SIZE = 50  # D607-04
GROUP_PREFIX = "group:"
RELATION_LABELS = {"references": "REFERENCES", "supersedes": "SUPERSEDES"}

_VERSION_COUNTS = text("""
    SELECT (SELECT count(*) FROM chunks c WHERE c.document_version_id = :v AND c.status = 'active') AS chunks,
           (SELECT count(*) FROM chunk_tags t JOIN chunks c ON c.id = t.chunk_id
            WHERE c.document_version_id = :v AND c.status = 'active') AS chunk_tags,
           (SELECT count(*) FROM document_version_tags vt WHERE vt.document_version_id = :v) AS version_tags
""")
_VERSION_TAGS = text("""
    SELECT t.tag_id FROM chunk_tags t JOIN chunks c ON c.id = t.chunk_id
    WHERE c.document_version_id = :v AND c.status = 'active'
    UNION
    SELECT vt.tag_id FROM document_version_tags vt WHERE vt.document_version_id = :v
""")


# ---------------------------------------------------------------------------------------------------------------
# State kept for the layered graph


def refresh_document_graph(session: Session, document_ids: Iterable[UUID]) -> None:
    """Recompute the graph state of these documents: manifest columns, then document tags and project tag use."""
    ids = sorted(set(document_ids), key=str)
    refresh_document_state(session, ids)
    refresh_document_tags(session, ids)


def refresh_document_state(session: Session, document_ids: Iterable[UUID]) -> None:
    """Manifest columns: publish time, visibility and the live version graph's chunk and edge counts."""
    session.flush()
    for document_id in sorted(set(document_ids), key=str):
        manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document_id))
        if manifest is None:
            continue
        state = session.execute(select(Document.is_deleted, Document.status, Document.project_id, DocumentVersion.status,
                                       DocumentVersion.project_id, DocumentVersion.document_id, DocumentVersion.published_at)
                                .join(DocumentVersion, DocumentVersion.id == manifest.document_version_id)
                                .where(Document.id == document_id)).one_or_none()
        visible = bool(state and manifest.index_ready and not state[0] and state[1] == "active" and state[3] == "active"
                       and state[2] == manifest.project_id and state[4] == manifest.project_id and state[5] == document_id)
        manifest.published_at = (state[6] if state and state[6] else None) or manifest.published_at or manifest.created_at
        manifest.graph_visible = visible
        if visible:
            counts = session.execute(_VERSION_COUNTS, {"v": manifest.document_version_id}).one()
            manifest.graph_chunk_count = int(counts.chunks)
            manifest.graph_edge_count = 2 + int(counts.chunks) + int(counts.chunk_tags) + int(counts.version_tags)
        else:
            manifest.graph_chunk_count = manifest.graph_edge_count = 0
    session.flush()


def refresh_document_tags(session: Session, document_ids: Iterable[UUID]) -> None:
    """Document tags and project tag use, from the manifest state above.

    Tag use rows are changed together at the end and in tag order, so callers run this last in their transaction:
    concurrent publishes sharing a tag then hold that row only briefly and never deadlock on each other.
    """
    session.flush()
    deltas: Counter[tuple[UUID, UUID]] = Counter()
    for document_id in sorted(set(document_ids), key=str):
        manifest = session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document_id))
        tags: set[UUID] = set()
        if manifest is not None and manifest.graph_visible:
            tags = set(session.scalars(_VERSION_TAGS, {"v": manifest.document_version_id}))
        current = {row.tag_id: row.project_id for row in session.scalars(
            select(GraphDocumentTag).where(GraphDocumentTag.document_id == document_id))}
        removed, added = set(current) - tags, tags - set(current)
        if removed:
            session.execute(delete(GraphDocumentTag).where(GraphDocumentTag.document_id == document_id,
                                                           GraphDocumentTag.tag_id.in_(removed)))
            for tag_id in removed:
                deltas[(current[tag_id], tag_id)] -= 1
        if added:
            session.execute(pg_insert(GraphDocumentTag).values(
                [{"document_id": document_id, "tag_id": tag_id, "project_id": manifest.project_id} for tag_id in sorted(added, key=str)]))
            for tag_id in added:
                deltas[(manifest.project_id, tag_id)] += 1
    session.flush()
    for (project_id, tag_id), delta in sorted(deltas.items(), key=lambda item: (str(item[0][0]), str(item[0][1]))):
        if delta > 0:
            statement = pg_insert(GraphProjectTagUsage).values(project_id=project_id, tag_id=tag_id, document_count=delta)
            session.execute(statement.on_conflict_do_update(
                index_elements=["project_id", "tag_id"],
                set_={"document_count": GraphProjectTagUsage.document_count + delta}))
        elif delta < 0:
            remaining = session.scalar(update(GraphProjectTagUsage).where(GraphProjectTagUsage.project_id == project_id,
                GraphProjectTagUsage.tag_id == tag_id, GraphProjectTagUsage.document_count + delta > 0)
                .values(document_count=GraphProjectTagUsage.document_count + delta).returning(GraphProjectTagUsage.document_count))
            if remaining is None:
                session.execute(delete(GraphProjectTagUsage).where(GraphProjectTagUsage.project_id == project_id,
                                                                   GraphProjectTagUsage.tag_id == tag_id))
    session.flush()


# ---------------------------------------------------------------------------------------------------------------
# Totals


def graph_totals(session: Session, project_id: UUID) -> tuple[int, int, dict[str, int]]:
    """(total nodes, total edges, nodes per type) of the whole published graph of a project (GRAPHCOUNT607-001)."""
    documents, chunks, version_edges = session.execute(select(
        func.count(), func.coalesce(func.sum(ActiveVersionManifest.graph_chunk_count), 0),
        func.coalesce(func.sum(ActiveVersionManifest.graph_edge_count), 0)).where(
        ActiveVersionManifest.project_id == project_id, ActiveVersionManifest.index_ready.is_(True),
        ActiveVersionManifest.graph_visible.is_(True))).one()
    if not documents:
        return 0, 0, {}
    tags = session.scalar(select(func.count()).select_from(GraphProjectTagUsage).where(GraphProjectTagUsage.project_id == project_id)) or 0
    relations = session.scalar(select(func.count()).select_from(GraphDocumentRelation).where(GraphDocumentRelation.project_id == project_id)) or 0
    counts = {"Project": 1, "Document": int(documents), "DocumentVersion": int(documents), "Chunk": int(chunks), "Tag": int(tags)}
    counts = {key: value for key, value in counts.items() if value}
    return sum(counts.values()), int(version_edges) + int(relations), counts


def last_synchronized(session: Session, project_id: UUID) -> datetime | None:
    """Completion time of the last graph synchronization of a version that is shown (CHG-495 `updated_at`)."""
    return session.scalar(text("""
        SELECT g.completed_at FROM graph_sync_jobs g
        WHERE g.project_id = :p AND g.status = 'completed' AND g.completed_at IS NOT NULL
          AND EXISTS (SELECT 1 FROM active_version_manifests m WHERE m.document_version_id = g.document_version_id
                      AND m.project_id = :p AND m.graph_visible AND m.index_ready)
        ORDER BY g.completed_at DESC LIMIT 1
    """), {"p": project_id})


# ---------------------------------------------------------------------------------------------------------------
# Layers


@dataclass(frozen=True)
class GroupRange:
    first: tuple[datetime, UUID]
    last: tuple[datetime, UUID]
    depth: int

    def token(self) -> str:
        raw = json.dumps({"v": 1, "a": [self.first[0].isoformat(), str(self.first[1])],
                          "b": [self.last[0].isoformat(), str(self.last[1])], "d": self.depth}, separators=(",", ":"))
        return GROUP_PREFIX + base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

    @classmethod
    def parse(cls, node_id: str) -> GroupRange:
        try:
            body = node_id.removeprefix(GROUP_PREFIX)
            data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            if data.get("v") != 1:
                raise ValueError("version")
            first = (datetime.fromisoformat(data["a"][0]), UUID(data["a"][1]))
            last = (datetime.fromisoformat(data["b"][0]), UUID(data["b"][1]))
            depth = int(data["d"])
            if first[0].tzinfo is None or last[0].tzinfo is None or depth < 1 or (first[0], str(first[1])) > (last[0], str(last[1])):
                raise ValueError("range")
        except (ValueError, KeyError, TypeError, IndexError, binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise not_found() from exc
        return cls(first, last, depth)


@dataclass
class Layer:
    """Nodes and edges in the shape of `ProjectGraphResponse` (dicts), plus whether the node limit cut it."""
    nodes: list[dict]
    edges: list[dict]
    truncated: bool = False
    document_versions: dict[UUID, UUID] | None = None  # visible documents of this layer -> live version


def not_found() -> AppError:
    return AppError("graph_node_not_found", "Graph node was not found in the authorized Project scope", status_code=404)


_RANGE = """
    FROM active_version_manifests
    WHERE project_id = :p AND index_ready AND graph_visible
      AND (CAST(:a_t AS timestamptz) IS NULL OR (published_at, document_id) >= (CAST(:a_t AS timestamptz), CAST(:a_id AS uuid)))
      AND (CAST(:b_t AS timestamptz) IS NULL OR (published_at, document_id) <= (CAST(:b_t AS timestamptz), CAST(:b_id AS uuid)))
"""
_RANGE_COUNT = text("SELECT count(*) " + _RANGE)
_RANGE_ROWS = text("""
    SELECT rn, published_at, document_id FROM (
        SELECT published_at, document_id, row_number() OVER (ORDER BY published_at, document_id) AS rn
    """ + _RANGE + """
    ) ranked WHERE rn = ANY(:wanted)
""").bindparams(bindparam("wanted", type_=ARRAY(BigInteger)))
_RANGE_DOCUMENTS = text("SELECT document_id " + _RANGE + " ORDER BY published_at, document_id")


def _range_params(project_id: UUID, group: GroupRange | None) -> dict:
    if group is None:
        return {"p": project_id, "a_t": None, "a_id": None, "b_t": None, "b_id": None}
    return {"p": project_id, "a_t": group.first[0], "a_id": group.first[1], "b_t": group.last[0], "b_id": group.last[1]}


def layer(session: Session, settings: Settings, project: Project, group: GroupRange | None, node_limit: int) -> Layer:
    """The project's top layer (`group` None) or the next layer of a group (GRAPHLAYER607-001)."""
    params = _range_params(project.id, group)
    total = int(session.scalar(_RANGE_COUNT, params) or 0)
    parent = str(project.id) if group is None else group.token()
    nodes: list[dict] = [_project_node(project)] if group is None else []
    if total == 0:
        if group is not None:
            raise not_found()
        return Layer(nodes=[], edges=[], document_versions={})
    leaf = max(1, min(LEAF_SIZE, node_limit - len(nodes)))
    fanout = max(2, min(GROUP_FANOUT, node_limit - len(nodes)))
    edges: list[dict] = []
    if total <= leaf:
        document_ids = list(session.scalars(_RANGE_DOCUMENTS, params))
        documents = document_nodes(session, project.id, document_ids)
        relation = "PROJECT_HAS_DOCUMENT" if group is None else "GROUP_HAS_DOCUMENT"
        nodes.extend(documents.nodes)
        edges.extend(_edge(parent, node["id"], relation) for node in documents.nodes)
        edges.extend(relations_between(session, project.id, list(documents.document_versions)))
        return Layer(nodes=nodes, edges=edges, document_versions=documents.document_versions)
    count = min(fanout, -(-total // leaf))
    # Even split: group sizes differ by at most one document (1,000 documents → 20 × 50).
    bounds = [(index * total // count + 1, (index + 1) * total // count) for index in range(count)]
    wanted = sorted({rank for pair in bounds for rank in pair})
    rows = {int(row.rn): (row.published_at, row.document_id) for row in session.execute(_RANGE_ROWS, {**params, "wanted": wanted})}
    depth = 1 if group is None else group.depth + 1
    for first_rank, last_rank in bounds:
        child = GroupRange(rows[first_rank], rows[last_rank], depth)
        node = {"id": child.token(), "type": "DocumentGroup",
                "label": f"{child.first[0].date().isoformat()} – {child.last[0].date().isoformat()}",
                "metadata": {"document_count": last_rank - first_rank + 1, "first_published_at": child.first[0].isoformat(),
                             "last_published_at": child.last[0].isoformat(), "depth": depth}}
        node["metadata"]["technical_id"] = node["id"]
        nodes.append(node)
        edges.append(_edge(parent, node["id"], "HAS_GROUP"))
    return Layer(nodes=nodes, edges=edges, document_versions={})


def _project_node(project: Project) -> dict:
    return {"id": str(project.id), "type": "Project", "label": project.name,
            "metadata": {"name": project.name, "technical_id": str(project.id), "status": project.status}}


def _edge(source: str, target: str, kind: str, metadata: dict | None = None) -> dict:
    return {"id": f"{source}:{target}:{kind}", "source": source, "target": target, "type": kind, "metadata": metadata or {}}


def document_nodes(session: Session, project_id: UUID, document_ids: list[UUID]) -> Layer:
    """Document nodes (with the live version's label, status, publish time, chunk and tag counts) of visible documents."""
    if not document_ids:
        return Layer(nodes=[], edges=[], document_versions={})
    rows = session.execute(select(Document.id, Document.title, Document.source_type, DocumentVersion.id, DocumentVersion.version_label,
                                  DocumentVersion.status, ActiveVersionManifest.published_at, ActiveVersionManifest.graph_chunk_count)
                           .join(ActiveVersionManifest, ActiveVersionManifest.document_id == Document.id)
                           .join(DocumentVersion, DocumentVersion.id == ActiveVersionManifest.document_version_id)
                           .where(Document.id.in_(document_ids), ActiveVersionManifest.project_id == project_id,
                                  ActiveVersionManifest.graph_visible.is_(True), ActiveVersionManifest.index_ready.is_(True))).all()
    tag_counts = dict(session.execute(select(GraphDocumentTag.document_id, func.count()).where(
        GraphDocumentTag.document_id.in_(document_ids)).group_by(GraphDocumentTag.document_id)).all())
    by_id = {row[0]: row for row in rows}
    nodes, versions = [], {}
    for document_id in document_ids:
        row = by_id.get(document_id)
        if row is None:
            continue
        _, title, source_type, version_id, version_label, version_status, published_at, chunk_count = row
        versions[document_id] = version_id
        nodes.append({"id": str(document_id), "type": "Document", "label": title,
                      "metadata": {"title": title, "project_id": str(project_id), "source_type": source_type,
                                   "technical_id": str(document_id), "version_label": version_label, "version_status": version_status,
                                   "document_version_ids": [str(version_id)],
                                   "published_at": published_at.isoformat() if published_at else None,
                                   "chunk_count": int(chunk_count), "tag_count": int(tag_counts.get(document_id, 0))}})
    return Layer(nodes=nodes, edges=[], document_versions=versions)


def relations_between(session: Session, project_id: UUID, document_ids: list[UUID]) -> list[dict]:
    """REFERENCES / SUPERSEDES edges whose two ends are both in `document_ids` (GRAPHLAYER607-002, D607-07)."""
    if len(document_ids) < 2:
        return []
    rows = session.execute(select(GraphDocumentRelation).where(GraphDocumentRelation.project_id == project_id,
        GraphDocumentRelation.source_document_id.in_(document_ids), GraphDocumentRelation.target_document_id.in_(document_ids))).scalars()
    return [_edge(str(row.source_document_id), str(row.target_document_id), RELATION_LABELS[row.relation], {"count": row.reference_count})
            for row in sorted(rows, key=lambda r: (str(r.source_document_id), str(r.target_document_id), r.relation))]


def relations_of(session: Session, project_id: UUID, document_id: UUID, limit: int) -> tuple[list[GraphDocumentRelation], bool]:
    """Edges with `document_id` at either end, keeping at most `limit` partner documents; True when some were left out."""
    rows = list(session.scalars(select(GraphDocumentRelation).where(GraphDocumentRelation.project_id == project_id,
        (GraphDocumentRelation.source_document_id == document_id) | (GraphDocumentRelation.target_document_id == document_id))
        .order_by(GraphDocumentRelation.source_document_id, GraphDocumentRelation.target_document_id, GraphDocumentRelation.relation)
        .limit(max(0, limit) * 4 + 1)))
    partners: set[UUID] = set()
    kept: list[GraphDocumentRelation] = []
    for row in rows:
        partner = row.target_document_id if row.source_document_id == document_id else row.source_document_id
        if partner not in partners and len(partners) >= limit:
            return kept, True
        partners.add(partner)
        kept.append(row)
    return kept, len(rows) > max(0, limit) * 4


def visible_manifest(session: Session, project_id: UUID, document_id: UUID) -> ActiveVersionManifest | None:
    return session.scalar(select(ActiveVersionManifest).where(ActiveVersionManifest.document_id == document_id,
        ActiveVersionManifest.project_id == project_id, ActiveVersionManifest.graph_visible.is_(True),
        ActiveVersionManifest.index_ready.is_(True)))


# ---------------------------------------------------------------------------------------------------------------
# Neo4j checks and paths


def check_documents(settings: Settings, document_versions: dict[UUID, UUID]) -> None:
    """GRAPHCHECK607-001: every document of a layer has its Document node and live DocumentVersion in Neo4j."""
    if not document_versions:
        return
    from app.domain.graph_reconciliation import Neo4jProjectionStore
    expected = [{"id": str(document_id), "version": str(version_id)} for document_id, version_id in sorted(document_versions.items(), key=str)]

    def read(tx):
        return [(row["id"], row["present"]) for row in tx.run("""
            UNWIND $docs AS d
            OPTIONAL MATCH (n:Document {id: d.id})-[:DOCUMENT_HAS_VERSION]->(v:DocumentVersion {id: d.version})
            RETURN d.id AS id, count(v) > 0 AS present
            """, docs=expected)]

    with Neo4jProjectionStore(settings).connection() as graph:
        rows = graph.execute_read(read)
    if len(rows) != len(expected) or not all(present for _, present in rows):
        raise AppError("graph_projection_not_ready", "Graph projection is not ready", status_code=503)


def document_path(session: Session, settings: Settings, project_id: UUID, source_id: str, target_id: str,
                  max_depth: int) -> tuple[list[str], list[dict]]:
    """GRAPHPATH607-001: shortest path between two visible documents over REFERENCES / SUPERSEDES (either way)."""
    ids: list[UUID] = []
    for raw in (source_id, target_id):
        try:
            ids.append(UUID(raw))
        except ValueError as exc:
            raise not_found() from exc
    if any(visible_manifest(session, project_id, document_id) is None for document_id in ids):
        raise not_found()
    if ids[0] == ids[1]:
        return [str(ids[0])], []
    from app.domain.graph_reconciliation import Neo4jProjectionStore
    depth = max(1, min(int(max_depth), 8))

    def read(tx):
        row = tx.run(f"""
            MATCH (a:Document {{id: $a}}), (b:Document {{id: $b}})
            MATCH p = shortestPath((a)-[:REFERENCES|SUPERSEDES*..{depth}]-(b))
            RETURN [n IN nodes(p) | n.id] AS nodes,
                   [r IN relationships(p) | {{source: startNode(r).id, target: endNode(r).id, type: type(r), count: r.count}}] AS rels
            """, a=str(ids[0]), b=str(ids[1])).single()
        return (list(row["nodes"]), list(row["rels"])) if row else ([], [])

    with Neo4jProjectionStore(settings).connection() as graph:
        node_ids, rels = graph.execute_read(read)
    edges = [_edge(rel["source"], rel["target"], rel["type"], {"count": rel["count"]}) for rel in rels]
    return node_ids, edges
