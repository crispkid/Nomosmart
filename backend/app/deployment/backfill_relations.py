"""CHG-446 SUPER446-007: add supersede relations to chunks extracted before CHG-446.
CHG-447 RELINK447-003: first release resolved rows whose target document is deleted, so they can map again.

Usage (inside the backend container, shell access required): python -m app.deployment.backfill_relations
Safe to repeat: chunks that already have a supersede row for the same name are skipped; reference rows are never
changed (except releasing deleted targets). Afterwards unresolved rows are resolved where possible and published reference edges are synchronized.
Prints counts only."""
from __future__ import annotations

import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import DocumentVersion, Project
from app.db.session import get_session_factory
from app.domain.chunk_references import backfill_supersedes, release_deleted_target, resolve_pending_references
from app.domain.graph_references import sync_reference_edges, visible_document_ids


_OPEN_STATUSES = ("active", "submission_ready", "awaiting_confirmation", "pending_manager_review", "pending_owner_review", "approved")


def backfill_project(session: Session, project_id: UUID) -> dict[str, int]:
    """One project's backfill, committed; returns its counts (graph_projects is 1 when its edges were synchronized)."""
    versions = session.scalars(select(DocumentVersion).where(DocumentVersion.project_id == project_id,
                                                             DocumentVersion.status.in_(_OPEN_STATUSES))).all()
    counts = {"versions": len(versions), "released": release_deleted_target(session, project_id),
              "added": sum(backfill_supersedes(session, version) for version in versions)}
    counts["resolved"] = resolve_pending_references(session, project_id)
    counts["graph_projects"] = 0
    session.commit()
    if counts["released"] or counts["added"] or counts["resolved"]:
        # CHG-607 REFSYNC607-001: every visible document's edges, in batches.
        sync_reference_edges(session, get_settings(), project_id, visible_document_ids(session, project_id))
        session.commit()
        counts["graph_projects"] = 1
    return counts


def main() -> None:
    totals = {"versions": 0, "released": 0, "added": 0, "resolved": 0, "graph_projects": 0}
    with get_session_factory()() as session:
        for project_id in list(session.scalars(select(Project.id).where(Project.status == "active"))):
            for key, value in backfill_project(session, project_id).items():
                totals[key] += value
    print(json.dumps(totals))

if __name__ == "__main__":
    main()
