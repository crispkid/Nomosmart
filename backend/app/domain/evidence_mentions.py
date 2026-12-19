"""CHG-611: ask the trigger-kept evidence_mentions table (V090) whether history rows mention ids or index names.

The residue cleanups used to cast five history tables' JSON to text and search it across every project. The table
records the same facts at write time, so each question is an index lookup.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import EvidenceMention

CHAT_RECORDS, VALIDATION_RUNS, VALIDATION_RUN_ITEMS, APPROVAL_EVIDENCE, PUBLIC_API_LOGS = 1, 2, 3, 4, 5
ALL_SOURCES = (CHAT_RECORDS, VALIDATION_RUNS, VALIDATION_RUN_ITEMS, APPROVAL_EVIDENCE, PUBLIC_API_LOGS)
SOURCE_TABLES = {CHAT_RECORDS: "chat_records", VALIDATION_RUNS: "validation_runs",
                 VALIDATION_RUN_ITEMS: "validation_run_items", APPROVAL_EVIDENCE: "approval_evidence_manifests",
                 PUBLIC_API_LOGS: "public_api_request_logs"}
# D611-03: the triggers record the core of a staging index name, with and without its edit suffix.
_STAGING_CORE = re.compile(r"staging-p[0-9a-f]{8}-v[0-9a-f]{8}(?:-edit-[0-9a-f]{32})?")


def lookup_values(values: Iterable[object]) -> list[str]:
    """The table keys a set of ids and index names is recorded under: lower case, plus staging index name cores."""
    keys: set[str] = set()
    for value in values:
        text = str(value).strip().lower()
        if not text:
            continue
        keys.add(text)
        # An edit index's own core only: its base index is another index, and rows naming the base do not name it.
        keys.update(_STAGING_CORE.findall(text))
    return sorted(keys)


def mentioned(session: Session, values: Iterable[object], sources: Iterable[int] = ALL_SOURCES) -> bool:
    """MENTCHK611-001: True when any history row of these sources mentions one of `values`, in any project."""
    keys = lookup_values(values)
    if not keys:
        return False
    return session.scalar(select(EvidenceMention.source_id).where(
        EvidenceMention.mentioned.in_(keys), EvidenceMention.source_table.in_(tuple(sources))).limit(1)) is not None


def shape_anomaly(session: Session, project_id: UUID) -> bool:
    """MENTSHAPE611-001: True when a history row of the project has JSON in a shape the cleanup cannot read."""
    return session.scalar(select(EvidenceMention.source_id).where(
        EvidenceMention.mentioned == f"shape:{project_id}").limit(1)) is not None
