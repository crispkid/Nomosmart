"""The project document list: paged reads with name search, state filter and order, and the counts of each state.

The state rules follow what the document cards show (CHG-629 DOCSUM629-001): a version under review, being published or
published decides the state by itself; otherwise the latest run of the latest version does.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, case, desc, func, or_, select
from sqlalchemy.orm import Session

from app.db.models import Document, DocumentVersion, PipelineRun
from app.domain.document_imports import latest_versions
from app.domain.queued_extraction import hidden_cancelled_run

DocumentState = Literal["processing", "failed", "ready_for_extraction", "inactive"]
DocumentSort = Literal["updated_at", "title"]

_PUBLISHING = ("publishing", "production_indexing", "graph_syncing")
_VERSION_DECIDES = (*_PUBLISHING, "pending_manager_review", "pending_owner_review", "approved", "active", "review_rejected")
_RUN_EXECUTING = ("running", "processing", *_PUBLISHING)
# Version statuses that show a run even when no run row is left; the rest without a run wait for extraction.
_SHOWN_AS_RUN = ("processing", "submission_ready", "pending_manager_review", "pending_owner_review", "approved", *_PUBLISHING, "active")


@dataclass(frozen=True)
class DocumentListPosition:
    """Keyset position after a document in list order."""

    updated_at: datetime
    title: str
    document_id: UUID


class _DocumentStates:
    """The latest version and its latest visible run of each document, and the condition of every state on them."""

    def __init__(self) -> None:
        self.version = (select(DocumentVersion.id, DocumentVersion.status)
                        .where(DocumentVersion.document_id == Document.id, DocumentVersion.content_update_cancelled.is_(False))
                        .order_by(desc(DocumentVersion.version_major), desc(DocumentVersion.extraction_revision))
                        .limit(1).correlate(Document).lateral("latest_version"))
        self.run = (select(PipelineRun.status)
                    .where(PipelineRun.document_version_id == self.version.c.id, ~hidden_cancelled_run())
                    .order_by(desc(PipelineRun.created_at))
                    .limit(1).correlate(self.version).lateral("latest_run"))
        version, run = func.coalesce(self.version.c.status, ""), func.coalesce(self.run.c.status, "")
        run_decides = version.not_in(_VERSION_DECIDES)
        self.conditions = {
            "processing": or_(version.in_(_PUBLISHING), and_(run_decides, or_(run.in_(_RUN_EXECUTING), and_(run == "", version == "processing")))),
            "failed": and_(run_decides, run == "failed"),
            "ready_for_extraction": and_(run == "", version.not_in(_SHOWN_AS_RUN)),
            "inactive": Document.status == "inactive",
        }

    def join(self, statement):
        return statement.outerjoin(self.version, self.version.c.id.is_not(None)).outerjoin(self.run, self.run.c.status.is_not(None))


def _live_documents(project_id: UUID):
    return select(Document).where(Document.project_id == project_id, Document.is_deleted.is_(False))


def document_rows(
    session: Session,
    project_id: UUID,
    *,
    query: str | None = None,
    state: DocumentState | None = None,
    sort: DocumentSort = "updated_at",
    after: DocumentListPosition | None = None,
    limit: int,
) -> list[tuple[Document, DocumentVersion | None, PipelineRun | None]]:
    """Up to LIMIT documents after AFTER, each with its latest version and run."""
    statement = _live_documents(project_id)
    if query:
        statement = statement.where(Document.title.icontains(query, autoescape=True))
    if state:
        states = _DocumentStates()
        statement = states.join(statement).where(states.conditions[state])
    if sort == "title":
        if after is not None:
            statement = statement.where(or_(Document.title > after.title, and_(Document.title == after.title, Document.id > after.document_id)))
        statement = statement.order_by(Document.title, Document.id)
    else:
        if after is not None:
            # OPT424-016: keyset over (updated_at DESC, title ASC, id ASC).
            statement = statement.where(or_(
                Document.updated_at < after.updated_at,
                and_(Document.updated_at == after.updated_at, or_(
                    Document.title > after.title,
                    and_(Document.title == after.title, Document.id > after.document_id),
                )),
            ))
        statement = statement.order_by(desc(Document.updated_at), Document.title, Document.id)
    return latest_versions(session, list(session.scalars(statement.limit(limit))))


def selected_document_rows(session: Session, project_id: UUID, document_ids: Sequence[UUID]) -> list[tuple[Document, DocumentVersion | None, PipelineRun | None]]:
    """The named documents that are live in this project, newest update first; other IDs are left out."""
    statement = _live_documents(project_id).where(Document.id.in_(document_ids)).order_by(desc(Document.updated_at), Document.title, Document.id)
    return latest_versions(session, list(session.scalars(statement)))


def document_counts(session: Session, project_id: UUID) -> dict[str, Any]:
    """How many live documents the project has, and how many are in each state."""
    states = _DocumentStates()
    columns = [func.count().label("total"), func.count(case((Document.status == "active", 1))).label("active"),
               *(func.count(case((condition, 1))).label(name) for name, condition in states.conditions.items())]
    statement = states.join(select(*columns).select_from(Document)).where(Document.project_id == project_id, Document.is_deleted.is_(False))
    return dict(session.execute(statement).one()._mapping)
