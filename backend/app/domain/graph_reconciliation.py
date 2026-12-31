"""Bounded Neo4j reconciliation. No embedding, indexing or publication actions."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Iterator

from neo4j.exceptions import Neo4jError, ServiceUnavailable, SessionExpired
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, brief_neo4j_waits, shared_neo4j_driver
from app.core.errors import AppError
from app.db.models import ActiveVersionManifest, ApprovalRequest, Chunk, Document, DocumentVersion, Project
from app.domain.graph_projection import (GraphProjection, LABELS, PROJECTION_VERSION, RELATIONS, TAG_RELATIONS,
    build_graph_projection, canonical_graph, digest, edge_key, graph_difference)
from app.domain.graph_lookup import VERSION_NODES, per_label

NODE_PROPERTIES = {
    "Project": ("name",), "Document": ("title", "project_id", "source_type"),
    "DocumentVersion": ("version_label", "project_id", "document_id"),
    "Chunk": ("title", "chunk_index", "content_type", "project_id", "document_version_id"),
    "Tag": ("name", "project_id"),
}
EDGE_PROPERTIES = ("source", "created_at", "confidence_score", "model_id", "llm_model_id", "prompt_version",
                   "system_prompt_version_id", "system_prompt_content_hash")


@dataclass(frozen=True)
class GraphComparison:
    graph: dict
    receipt: str | None
    source_digest: str
    residues: tuple[dict, ...] = ()
    cleanup: dict = field(default_factory=dict)

    @property
    def target_digest(self) -> str:
        return digest({"graph": self.graph, "receipt": self.receipt, "residues": self.residues})

    def matches(self, projection: GraphProjection) -> bool:
        return (self.graph == projection.graph and self.receipt == projection.source_digest
                and not any(not row["protected_reason"] for row in self.residues))

    def report(self, projection: GraphProjection) -> dict:
        return {**projection.binding(), "target_digest": self.target_digest,
                "ready": self.matches(projection), "differences": graph_difference(projection.graph, self.graph),
                "node_count": len(self.graph["nodes"]), "edge_count": len(self.graph["edges"]),
                "residue": {"unprotected_count": sum(not r["protected_reason"] for r in self.residues),
                            "protected_count": sum(bool(r["protected_reason"]) for r in self.residues),
                            "removed_nodes": self.cleanup.get("removed_nodes", 0)}}


VERIFIED_GRAPH_TTL_SECONDS = 60.0


class VerifiedGraphs:
    """CHG-526 GRAPHVERIFY526-001: versions whose Neo4j graph matched their PostgreSQL projection recently.

    Kept per process. The key includes the projection's source digest, so any PostgreSQL change is verified again at
    once; only a change made in Neo4j alone waits until the entry is older than the TTL (D526-02, D526-04).
    """

    def __init__(self, ttl: float = VERIFIED_GRAPH_TTL_SECONDS, limit: int = 4096):
        self.ttl, self.limit = ttl, limit
        self._verified: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(projection: GraphProjection) -> tuple[str, str]:
        return str(projection.version_id), projection.source_digest

    def fresh(self, projection: GraphProjection, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            verified_at = self._verified.get(self._key(projection))
        return verified_at is not None and now - verified_at < self.ttl

    def remember(self, projection: GraphProjection, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._verified) >= self.limit:
                self._verified = {key: at for key, at in self._verified.items() if now - at < self.ttl}
                if len(self._verified) >= self.limit:
                    self._verified.clear()
            self._verified[self._key(projection)] = now

    def clear(self) -> None:
        with self._lock:
            self._verified.clear()


VERIFIED_GRAPHS = VerifiedGraphs()


# GRAPHQ538-001, GRAPHREAD627-001: one branch per node label (graph_lookup.per_label), so each branch seeks the
# label's index. UNION drops only identical rows: a node carrying two graph labels is returned once (and still fails
# the single-label check below), while two distinct nodes with the same id stay separate because elementId differs.
NODES_BY_ID_QUERY = per_label("MATCH (n:{label}) USING INDEX SEEK n:{label}(id) WHERE n.id IN $ids "
                              "RETURN elementId(n) AS node, labels(n) AS labels, properties(n) AS props")

# GRAPHREAD627-001: the relationships of one version, found from its document and version nodes. `key` keeps two
# parallel relationships apart, so a duplicate still fails below. The second branch finds a version node that lost its
# graph label; other ends may carry any label and are checked where the rows are read.
_EDGE_COLUMNS = (" RETURN elementId(r) AS key, s.id AS source, t.id AS target, type(r) AS kind, properties(r) AS props,"
                 " labels(s) AS source_labels, labels(t) AS target_labels")
EDGES_QUERY = " UNION ".join((
    per_label("MATCH (t:{label} {{id: $did}}) USING INDEX SEEK t:{label}(id) MATCH (s)-[r:PROJECT_HAS_DOCUMENT]->(t)" + _EDGE_COLUMNS),
    "MATCH (s:Document {id: $did}) USING INDEX SEEK s:Document(id) MATCH (s)-[r:DOCUMENT_HAS_VERSION]->(t) WHERE t.id = $vid" + _EDGE_COLUMNS,
    per_label("MATCH (t:{label} {{id: $vid}}) USING INDEX SEEK t:{label}(id) MATCH (s)-[r:DOCUMENT_HAS_VERSION]->(t)" + _EDGE_COLUMNS),
    per_label("MATCH (s:{label} {{id: $vid}}) USING INDEX SEEK s:{label}(id) MATCH (s)-[r:VERSION_HAS_CHUNK|VERSION_HAS_TAG]->(t)" + _EDGE_COLUMNS),
    "MATCH (v:DocumentVersion {id: $vid}) USING INDEX SEEK v:DocumentVersion(id) "
    "MATCH (v)-[:VERSION_HAS_CHUNK]->(s)-[r:CHUNK_HAS_TAG]->(t)" + _EDGE_COLUMNS,
))
# The chunks were read by id with exactly one graph label, so the Chunk label is enough here.
FOREIGN_PARENT_QUERY = ("MATCH (c:Chunk) USING INDEX SEEK c:Chunk(id) WHERE c.id IN $ids MATCH (v)-[:VERSION_HAS_CHUNK]->(c) "
                        "WHERE v.id IS NULL OR v.id <> $vid RETURN c.id LIMIT 1")


def conflict() -> AppError:
    return AppError("graph_identity_conflict", "Graph identity or relationship ownership is inconsistent", status_code=409)


class Neo4jProjectionStore:
    def __init__(self, settings: Settings):
        self.settings = settings

    @contextmanager
    def connection(self) -> Iterator:
        driver = shared_neo4j_driver(self.settings)
        try:
            with driver.session(database=self.settings.neo4j_database) as session:
                yield session
        except (Neo4jError, ServiceUnavailable, SessionExpired, OSError) as exc:
            raise AppError("graph_projection_not_ready", "Graph projection is not ready", status_code=503) from exc

    def wait_until_available(self) -> None:
        """GRAPHLOCK640-001: call before locking rows. Neo4j answers, or graph_projection_not_ready is raised after the
        caller's usual retry time, while nothing is locked."""
        with self.connection() as session:
            session.execute_read(lambda tx: tx.run("RETURN 1").consume())

    @contextmanager
    def references(self, projection, source_session=None, *, write=False):
        if source_session is not None:
            yield source_session
            return
        from app.db.session import get_session_factory
        from sqlalchemy import text
        with get_session_factory()() as db:
            if write:
                rows = []
                for model, identity in ((Project, projection.project_id), (Document, projection.document_id),
                                        (DocumentVersion, projection.version_id)):
                    row = db.scalar(select(model).where(model.id == identity).with_for_update())
                    if row is None:
                        raise conflict()
                    rows.append(row)
                project, document, version = rows
                if (project.status != "active" or document.is_deleted or document.project_id != project.id
                    or version.project_id != project.id or version.document_id != document.id
                    or build_graph_projection(db, project, document, version).binding() != projection.binding()):
                    raise AppError("graph_source_changed", "Graph source changed before repair", status_code=409)
            else:
                db.execute(text("SET TRANSACTION READ ONLY"))
            yield db

    def read(self, projection: GraphProjection, *, source_session=None) -> GraphComparison:
        with self.references(projection, source_session) as db, self.connection() as session:
            return session.execute_read(self._read, projection, db)

    @staticmethod
    def _read(tx, projection: GraphProjection, source_session) -> GraphComparison:
        vid, did = str(projection.version_id), str(projection.document_id)
        rows = list(tx.run(EDGES_QUERY, vid=vid, did=did))
        edges: list[dict] = []
        seen_edges = set()
        for row in rows:
            props = dict(row["props"])
            if props.get("projection_owner") not in (None, PROJECTION_VERSION):
                raise conflict()
            key = (row["source"], row["kind"], row["target"])
            if None in key or key in seen_edges:
                raise conflict()
            # The label-scoped node read below cannot see an endpoint without exactly one graph label; such an
            # endpoint was always a conflict, so it is checked here where its labels are known.
            if len(set(row["source_labels"]) & LABELS) != 1 or len(set(row["target_labels"]) & LABELS) != 1:
                raise conflict()
            seen_edges.add(key)
            edges.append({"source": key[0], "type": key[1], "target": key[2],
                          "properties": {k: props[k] for k in EDGE_PROPERTIES if k in props} if key[1] in TAG_RELATIONS else {}})
        identities = sorted({n["id"] for n in projection.graph["nodes"]} |
                            {e[k] for e in edges for k in ("source", "target")})
        nodes: list[dict] = []
        seen = set()
        receipt = None
        expected = {n["id"]: n for n in projection.graph["nodes"]}
        for row in tx.run(NODES_BY_ID_QUERY, ids=identities):
            props, labels = dict(row["props"]), set(row["labels"])
            key = props.get("id")
            kinds = labels & LABELS
            if key in seen or len(kinds) != 1:
                raise conflict()
            seen.add(key)
            kind = next(iter(kinds))
            if key in expected and expected[key]["type"] != kind:
                raise conflict()
            if kind == "Project" and key != str(projection.project_id):
                raise conflict()
            if props.get("project_id") not in (None, str(projection.project_id)):
                raise conflict()
            if kind == "Chunk" and props.get("document_version_id") not in (None, vid):
                raise conflict()
            if kind == "DocumentVersion" and (key != vid or props.get("document_id") not in (None, did)):
                raise conflict()
            if kind == "Document" and key != did:
                raise conflict()
            if kind == "Tag" and key not in expected and props.get("project_id") != str(projection.project_id):
                raise conflict()  # An obsolete tag needs explicit ownership evidence.
            nodes.append({"id": key, "type": kind, "properties": {k: props.get(k) for k in NODE_PROPERTIES[kind]}})
            if key == vid:
                receipt = props.get("graph_source_digest")
        # Legacy nodes may lack scope properties. Their existing structural
        # parent must still agree; never adopt a node owned by another version.
        for _row in tx.run(FOREIGN_PARENT_QUERY, ids=[n["id"] for n in nodes if n["type"] == "Chunk"], vid=vid):
            raise conflict()
        # Expected tags may already exist through another version. They are
        # included in the comparison but their assignments remain version-scoped.
        from app.domain.graph_residue import inventory
        return GraphComparison(canonical_graph(nodes, edges), receipt, projection.source_digest,
                               inventory(tx, projection, source_session))

    def reconcile(self, projection: GraphProjection, *, target_digest: str | None = None,
                  tags_only: bool = False, source_session=None) -> GraphComparison:
        with self.references(projection, source_session, write=True) as db, self.connection() as session:
            return session.execute_write(self._reconcile, projection, target_digest, tags_only, db)

    @classmethod
    def _reconcile(cls, tx, projection: GraphProjection, target_digest: str | None, tags_only: bool, source_session) -> GraphComparison:
        from app.domain.graph_residue import prune
        before = cls._read(tx, projection, source_session)
        if target_digest is not None and before.target_digest != target_digest:
            raise AppError("graph_target_changed", "Graph changed since comparison", status_code=409)
        cleanup = prune(tx, projection, source_session, before.residues, tags_only=tags_only)
        if cleanup["removed_nodes"]:  # CHG-525: read again only when the cleanup changed the graph
            before = cls._read(tx, projection, source_session)
        if before.matches(projection):
            return replace(before, cleanup=cleanup)
        expected_nodes = {n["id"]: n for n in projection.graph["nodes"]}
        expected_edges = {edge_key(e): e for e in projection.graph["edges"]}
        # Never delete structural/unknown edges or obsolete Chunk nodes as a
        # side effect of repairing tags. Require a separate reviewed repair.
        if any(n["id"] not in expected_nodes and n["type"] != "Tag" for n in before.graph["nodes"]):
            raise conflict()
        if any(edge_key(e) not in expected_edges and e["type"] not in TAG_RELATIONS for e in before.graph["edges"]):
            raise conflict()
        if tags_only:
            expected_structure = {edge_key(e) for e in projection.graph["edges"] if e["type"] not in TAG_RELATIONS}
            actual_structure = {edge_key(e) for e in before.graph["edges"] if e["type"] not in TAG_RELATIONS}
            actual_ids = {n["id"] for n in before.graph["nodes"]}
            if expected_structure != actual_structure or any(n["id"] not in actual_ids for n in projection.graph["nodes"] if n["type"] != "Tag"):
                raise AppError("graph_structure_repair_required", "Graph-only tag repair requires existing version structure", status_code=409)
        # CHG-525 GRAPHPERF525-002: one statement per node label, per obsolete relation type and per written
        # relation type, instead of one statement per node, relationship and stale property.
        if any(node["type"] not in LABELS for node in projection.graph["nodes"]):
            raise conflict()
        for label, rows in _grouped(projection.graph["nodes"], lambda node: node["type"]).items():
            # Properties are allowed canonical metadata, never raw content.
            tx.run(f"UNWIND $rows AS row MERGE (n:{label} {{id: row.id}}) SET n += row.props",
                   rows=[{"id": node["id"], "props": node["properties"]} for node in rows]).consume()
        obsolete = [edge for edge in before.graph["edges"] if edge_key(edge) not in expected_edges]
        if any(edge["type"] not in TAG_RELATIONS for edge in obsolete):
            raise conflict()
        found_types = {node["id"]: node["type"] for node in before.graph["nodes"]}  # one node and one label per id, checked by _read
        for (relation, source_label, target_label), rows in _grouped(
                obsolete, lambda edge: (edge["type"], found_types[edge["source"]], found_types[edge["target"]])).items():
            tx.run(f"UNWIND $rows AS row MATCH (s:{source_label} {{id: row.source}})-[r:{relation}]->(t:{target_label} {{id: row.target}}) DELETE r",
                   rows=[{"source": edge["source"], "target": edge["target"]} for edge in rows]).consume()
        if any(edge["type"] not in RELATIONS for edge in projection.graph["edges"]):
            raise conflict()
        node_types = {node["id"]: node["type"] for node in projection.graph["nodes"]}
        written = [edge for edge in projection.graph["edges"] if not tags_only or edge["type"] in TAG_RELATIONS]
        groups = _grouped(written, lambda edge: (edge["type"], node_types[edge["source"]], node_types[edge["target"]]))
        for (relation, source_label, target_label), rows in groups.items():
            # D525-04: the read above proved each id is one node of the expected label. D525-05: managed provenance
            # that no longer applies is set to null (removed) in the same SET; unknown properties are kept.
            tx.run(f"UNWIND $rows AS row MATCH (s:{source_label} {{id: row.source}}), (t:{target_label} {{id: row.target}}) "
                   f"MERGE (s)-[r:{relation}]->(t) SET r += row.props",
                   rows=[{"source": edge["source"], "target": edge["target"], "props": _edge_properties(edge)} for edge in rows]).consume()
        tx.run("MATCH (v:DocumentVersion {id: $id}) SET v.graph_source_digest=$digest, v.graph_projection_version=$format",
               id=str(projection.version_id), digest=projection.source_digest, format=PROJECTION_VERSION).consume()
        after = cls._read(tx, projection, source_session)
        # Removing the last obsolete tag edge can create a new physical orphan.
        late_cleanup = prune(tx, projection, source_session, after.residues, tags_only=tags_only)
        cleanup["removed_nodes"] += late_cleanup["removed_nodes"]
        if late_cleanup["removed_nodes"]:
            after = cls._read(tx, projection, source_session)
        if not after.matches(projection):
            raise AppError("graph_projection_mismatch", "Graph read-back did not match the canonical snapshot", status_code=503)
        return replace(after, cleanup=cleanup)


def _grouped(items, key) -> dict:
    groups: dict = {}
    for item in items:
        groups.setdefault(key(item), []).append(item)
    return groups


def _edge_properties(edge: dict) -> dict:
    props = {"projection_owner": PROJECTION_VERSION, **edge["properties"]}
    if edge["type"] in TAG_RELATIONS:
        props.update({key: None for key in EDGE_PROPERTIES if key not in props})
    return props


def locked_projection(session: Session, project_id, document_id, version_id, *, expected_binding: dict | None = None) -> GraphProjection:
    # Autoflush the caller's pending publication, then refresh identity-map
    # instances after waiting for locks. A stale cached ORM object is not a fence.
    session.flush()  # Application sessions deliberately disable autoflush.
    project = session.scalar(select(Project).where(Project.id == project_id).with_for_update().execution_options(populate_existing=True))
    document = session.scalar(select(Document).where(Document.id == document_id).with_for_update().execution_options(populate_existing=True))
    version = session.scalar(select(DocumentVersion).where(DocumentVersion.id == version_id).with_for_update().execution_options(populate_existing=True))
    if project is None or document is None or version is None or project.status != "active" or document.is_deleted or document.status != "active":
        raise AppError("graph_scope_inactive", "Graph synchronization scope is not active", status_code=409)
    if version.published_at is None or version.status not in {"active", "inactive"}:
        raise AppError("graph_version_not_published", "Only published version evidence can be synchronized", status_code=409)
    projection = build_graph_projection(session, project, document, version)
    if expected_binding is not None and projection.binding() != expected_binding:
        raise AppError("graph_source_changed", "Graph source changed since the work was requested", status_code=409)
    return projection


def synchronize_graph(session: Session, settings: Settings, project_id, document_id, version_id,
                      *, expected_binding: dict | None = None, target_digest: str | None = None,
                      tags_only: bool = False) -> GraphComparison:
    projection = locked_projection(session, project_id, document_id, version_id, expected_binding=expected_binding)
    result = Neo4jProjectionStore(settings).reconcile(projection, target_digest=target_digest,
                                                    tags_only=tags_only, source_session=session)
    # Locks are held through the caller's receipt/audit transaction. No external
    # graph operation commits the PostgreSQL transaction or modifies a manifest.
    current = locked_projection(session, project_id, document_id, version_id)
    if current.binding() != projection.binding():
        raise AppError("graph_source_changed", "Graph source changed during synchronization", status_code=409)
    return result


def clean_candidate_graph_residues(session, settings, project, document, version):
    """Remove only orphan residues; never write a candidate into the formal graph."""
    from app.domain.content_update_cleanup import require_unprotected_version
    from app.domain.graph_residue import inventory, prune
    require_unprotected_version(session, version)
    projection = build_graph_projection(session, project, document, version)

    def clean(tx):
        before = inventory(tx, projection, session)
        result = prune(tx, projection, session, before)
        after = inventory(tx, projection, session)
        if any(not row["protected_reason"] for row in after):
            raise AppError("graph_projection_mismatch", "Candidate graph residues remain", status_code=503)
        return result

    with brief_neo4j_waits(), Neo4jProjectionStore(settings).connection() as graph:
        return graph.execute_write(clean)


def clear_zero_candidate_chunks(session: Session, settings: Settings, version: DocumentVersion) -> None:
    """Separate from published tag repair; caller holds the version write lock.

    Keep shared nodes and version/tag relationships. Only demonstrably owned
    stale Chunk nodes/edges may be removed. Unknown edges fail before any write;
    ordinary DELETE (never DETACH) also rejects a late unexpected relationship.
    """
    if (version.published_at is not None or version.status != "submission_ready"
        or session.scalar(select(Chunk.id).where(Chunk.document_version_id == version.id, Chunk.status == "active").limit(1))
        or session.scalar(select(ActiveVersionManifest.id).where(ActiveVersionManifest.document_version_id == version.id).limit(1))
        or session.scalar(select(ApprovalRequest.id).where(ApprovalRequest.document_version_id == version.id).limit(1))):
        raise conflict()
    with brief_neo4j_waits(), Neo4jProjectionStore(settings).connection() as graph:
        graph.execute_write(_clear_zero_candidate_chunks, str(version.project_id), str(version.document_id), str(version.id))


def _clear_zero_candidate_chunks(tx, project_id: str, document_id: str, version_id: str) -> None:
    versions = list(tx.run(NODES_BY_ID_QUERY, ids=[version_id]))
    if len(versions) > 1 or any(set(row["labels"]) != {"DocumentVersion"}
        or row["props"].get("project_id") not in (None, project_id)
        or row["props"].get("document_id") not in (None, document_id) for row in versions):
        raise conflict()
    if tx.run("MATCH (d)-[:DOCUMENT_HAS_VERSION]->(v:DocumentVersion {id:$vid}) "
              "WHERE d.id IS NULL OR d.id <> $did RETURN d LIMIT 1", vid=version_id, did=document_id).single():
        raise conflict()
    rows = list(tx.run(f"CALL {{ {VERSION_NODES} }} RETURN elementId(n) AS key, labels(n) AS labels, properties(n) AS props",
                       vid=version_id))
    if not rows:
        return
    ids = [row["props"].get("id") for row in rows]
    if None in ids or len(set(ids)) != len(ids) or any(set(row["labels"]) != {"Chunk"}
        or row["props"].get("project_id") not in (None, project_id)
        or row["props"].get("document_version_id") not in (None, version_id) for row in rows):
        raise conflict()
    keys = [row["key"] for row in rows]
    edges = list(tx.run("""
        MATCH (c)-[r]-() WHERE elementId(c) IN $keys
        WITH DISTINCT r, startNode(r) AS s, endNode(r) AS t
        RETURN elementId(r) AS key, type(r) AS kind, properties(r) AS props,
               s.id AS source, t.id AS target, labels(s) AS source_labels, labels(t) AS target_labels,
               t.project_id AS target_project
        """, keys=keys))
    parents = set()
    for edge in edges:
        # The version read above finds labelled nodes only, so a parent that lost its label is refused here.
        structural = (edge["kind"] == "VERSION_HAS_CHUNK" and edge["source"] == version_id and edge["target"] in ids
                      and set(edge["source_labels"]) == {"DocumentVersion"})
        tag = (edge["kind"] == "CHUNK_HAS_TAG" and edge["source"] in ids
               and set(edge["target_labels"]) == {"Tag"} and edge["target_project"] == project_id)
        if not (structural or tag) or edge["props"].get("projection_owner") not in (None, PROJECTION_VERSION):
            raise conflict()
        if structural:
            parents.add(edge["target"])
    if any(row["props"]["id"] not in parents and (
        row["props"].get("project_id") != project_id or row["props"].get("document_version_id") != version_id) for row in rows):
        raise conflict()
    tx.run("MATCH ()-[r]->() WHERE elementId(r) IN $keys DELETE r", keys=[edge["key"] for edge in edges]).consume()
    tx.run("MATCH (c) WHERE elementId(c) IN $keys DELETE c", keys=keys).consume()
    tx.run("MATCH (v:DocumentVersion {id:$vid}) REMOVE v.graph_source_digest", vid=version_id).consume()
