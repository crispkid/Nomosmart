"""Project-scoped numbering, held in the caller's document transaction."""
from uuid import UUID

from sqlalchemy import Numeric, case, cast, func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import Document, Project


def allocate_document_code(session: Session, project_id: UUID) -> str:
    # Acquire before autoflush; a previous allocation in this transaction may
    # still be pending. Never commit here: the new row must keep the same lock.
    # NO KEY UPDATE: allocations and project status changes still wait for each
    # other, but rows that only reference the project do not. Processing holds
    # such a row when it asks for the file-processing policy, so take this lock
    # before load_policy(): waiting here while holding the policy can deadlock.
    with session.no_autoflush:
        status = session.scalar(
            select(Project.status).where(Project.id == project_id).with_for_update(key_share=True)
        )
    if status is None:
        raise AppError("project_not_found", "Project was not found", status_code=404)
    if status != "active":
        raise AppError("project_archived", "Archived projects cannot accept imports", status_code=409)
    session.flush()
    # Numeric (not int64 or lexicographic) also supports existing long codes.
    # CASE prevents casting legacy nonnumeric codes, regardless of query order.
    number = case(
        (Document.document_code.op("~")(r"^DOC-[0-9]+$"),
         cast(func.substr(Document.document_code, 5), Numeric)),
        else_=None,
    )
    highest = session.scalar(
        select(func.max(number)).where(Document.project_id == project_id)
    )
    return f"DOC-{int(highest or 0) + 1:06d}"
