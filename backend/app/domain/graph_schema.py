"""Neo4j constraints and indexes for the knowledge graph (CHG-536 GRAPHIDX536-001..004).

Every graph node is written with `MERGE (n:<Label> {id: ...})` and read by `id`, `project_id` or `document_version_id`.
Without schema those lookups scan every node. For each label, `id` gets a uniqueness constraint when no duplicate ids
exist; otherwise it gets a plain index and the duplicates are reported for an operator to resolve (Peter 2026-12-07
Q9 A). A later run turns the plain index into the constraint once the duplicates are gone.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.domain.graph_projection import LABELS

DUPLICATE_SAMPLE = 20
# Lookup properties beyond `id`: which labels carry them (graph_projection.build_projection).
LOOKUPS: dict[str, tuple[str, ...]] = {
    "project_id": ("Document", "DocumentVersion", "Chunk", "Tag"),
    # Only chunks carry it; the other labels are indexed (empty) so a node wrongly carrying it is found without a scan
    # (CHG-627 GRAPHCONF627-001).
    "document_version_id": tuple(sorted(LABELS)),
}


@dataclass
class GraphSchemaReport:
    unique_ids: list[str] = field(default_factory=list)  # labels whose id is enforced unique
    indexed_ids: list[str] = field(default_factory=list)  # labels with duplicates: id indexed, not enforced
    duplicates: dict[str, list[dict]] = field(default_factory=dict)  # label -> up to DUPLICATE_SAMPLE {"id", "count"}
    lookup_indexes: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {"unique_ids": self.unique_ids, "indexed_ids": self.indexed_ids, "lookup_indexes": self.lookup_indexes,
                "duplicates": self.duplicates}


def _name(*parts: str) -> str:
    return "nomosmart_" + "_".join(re.sub(r"(?<!^)(?=[A-Z])", "_", part).lower() for part in parts)


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        raise ValueError(f"invalid graph schema identifier: {value}")
    return value


def ensure_graph_schema(session, *, labels=LABELS, lookups: dict[str, tuple[str, ...]] | None = None) -> GraphSchemaReport:
    """Create the missing constraints and indexes with one Neo4j session (schema privileges required).

    Idempotent: names are fixed and every statement uses IF NOT EXISTS / IF EXISTS."""
    report = GraphSchemaReport()
    for label in sorted(labels):
        label = _identifier(label)
        unique, index = _name(label, "id", "unique"), _name(label, "id")
        rows = session.run(
            f"MATCH (n:{label}) WHERE n.id IS NOT NULL WITH n.id AS id, count(*) AS count WHERE count > 1 "
            "RETURN id, count ORDER BY count DESC, id LIMIT $limit", limit=DUPLICATE_SAMPLE).data()
        if rows:
            session.run(f"CREATE INDEX {index} IF NOT EXISTS FOR (n:{label}) ON (n.id)").consume()
            report.indexed_ids.append(label)
            report.duplicates[label] = [{"id": str(row["id"]), "count": int(row["count"])} for row in rows]
            continue
        # A plain index from an earlier run with duplicates would block the constraint on the same property.
        session.run(f"DROP INDEX {index} IF EXISTS").consume()
        session.run(f"CREATE CONSTRAINT {unique} IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE").consume()
        report.unique_ids.append(label)
    for prop, owners in sorted((lookups if lookups is not None else LOOKUPS).items()):
        prop = _identifier(prop)
        for label in owners:
            label = _identifier(label)
            name = _name(label, prop)
            session.run(f"CREATE INDEX {name} IF NOT EXISTS FOR (n:{label}) ON (n.{prop})").consume()
            report.lookup_indexes.append(name)
    return report
