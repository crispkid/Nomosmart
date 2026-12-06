"""CHG-426 REL426-021: concurrency-safe project tag lookup/creation."""
from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Tag


def get_or_create_project_tag(session: Session, project_id: UUID, name: str) -> Tag:
    """Return the project's tag with this exact (already normalized) name, creating it if absent.

    Concurrent extractions that create the same new tag must share one row instead of
    aborting on tags_project_id_name_key, so the insert is an upsert followed by a read.
    """
    tag = session.scalar(select(Tag).where(Tag.project_id == project_id, Tag.name == name))
    if tag is not None:
        return tag
    session.execute(insert(Tag).values(id=uuid4(), project_id=project_id, name=name, created_at=datetime.now(UTC))
                    .on_conflict_do_nothing(index_elements=[Tag.project_id, Tag.name]))
    return session.scalar(select(Tag).where(Tag.project_id == project_id, Tag.name == name)
                          .execution_options(populate_existing=True))


def get_or_create_project_tags(session: Session, project_id: UUID, names: list[str]) -> dict[str, Tag]:
    """CHG-527 TAGBATCH527-001: the project's tags with these exact (already normalized) names, missing ones created.

    The same upsert as get_or_create_project_tag in one statement per call instead of one per name. Names are inserted in
    sorted order so two concurrent calls take the unique-index locks in the same order.
    """
    wanted = sorted(set(names))
    if not wanted:
        return {}
    found = {tag.name: tag for tag in session.scalars(select(Tag).where(Tag.project_id == project_id, Tag.name.in_(wanted)))}
    missing = [name for name in wanted if name not in found]
    if missing:
        now = datetime.now(UTC)
        session.execute(insert(Tag).values([{"id": uuid4(), "project_id": project_id, "name": name, "created_at": now} for name in missing])
                        .on_conflict_do_nothing(index_elements=[Tag.project_id, Tag.name]))
        found.update({tag.name: tag for tag in session.scalars(select(Tag).where(Tag.project_id == project_id, Tag.name.in_(missing))
                                                                .execution_options(populate_existing=True))})
    return found
