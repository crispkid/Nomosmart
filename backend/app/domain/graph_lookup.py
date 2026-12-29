"""Cypher that starts from an indexed graph label (CHG-627 GRAPHREAD627-001).

A pattern without a label reads every node of the whole graph, whatever project it belongs to. These queries have one
branch per graph label, and each branch names the index it must seek (graph_schema creates them): on a graph that was
just filled quickly, Neo4j's statistics are out of date and it can otherwise choose a scan. Without the index Neo4j
ignores the hint and still answers correctly.

A node with none of the graph labels is found only through its relationships to a checked node (D627-02).
"""
from __future__ import annotations

from app.domain.graph_projection import LABELS


def per_label(branch: str) -> str:
    """`branch` once per graph label, joined by UNION (identical rows once). Write literal braces as {{ }}."""
    return " UNION ".join(branch.format(label=label) for label in sorted(LABELS))


# Every node that belongs to version $vid by property or as its chunk, as `n`; for use inside CALL { }.
VERSION_NODES = (
    per_label("MATCH (n:{label}) USING INDEX SEEK n:{label}(document_version_id) WHERE n.document_version_id = $vid RETURN n")
    + " UNION MATCH (v:DocumentVersion {id: $vid}) USING INDEX SEEK v:DocumentVersion(id) MATCH (v)-[:VERSION_HAS_CHUNK]->(n) RETURN n"
)
# How many nodes share each id of $ids, for ids that are not exactly one node.
REPEATED_IDS_QUERY = ("CALL { " + per_label("MATCH (n:{label}) USING INDEX SEEK n:{label}(id) WHERE n.id IN $ids RETURN n")
                      + " } WITH n.id AS id, count(n) AS c WHERE c <> 1 RETURN id LIMIT 1")
