"""Questions the knowledge base could not answer (CHG-637, CHG-638 GAPLIST638-001)."""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select

from app.db.models import ChatRecord, Project, ValidationRunItem
from app.domain.system_prompts import NO_ANSWER_PREFIXES

UNANSWERED_QUESTIONS_TOPIC = "unanswered_questions"


def no_answer():
    """The question got no answer. An answer marked as needing revision is counted by needs_revision_rate only."""
    return or_(*(ChatRecord.answer.startswith(prefix, autoescape=True) for prefix in NO_ANSWER_PREFIXES))


def unanswered_questions(project_ids: set[UUID] | None, date_from: datetime | None, date_to: datetime | None):
    """One row per project and question that still lacks knowledge at the end of the period, most asked first.

    A question leaves the list once it is asked again and answered, or once its latest judgment is "correct" (also for
    a reply without an answer: the question does not belong to the project). Rows name no asker.
    """
    unanswered = and_(no_answer(), ChatRecord.evaluation != "correct")
    asked = ChatRecord.created_at
    last_unanswered = func.max(asked).filter(unanswered)
    last_answered = func.max(asked).filter(ChatRecord.answer.is_not(None), ~unanswered)
    last_revision = func.max(asked).filter(ChatRecord.evaluation == "needs_revision")
    last_correct = func.max(asked).filter(ChatRecord.evaluation == "correct")
    still_unanswered = and_(last_unanswered.is_not(None), or_(last_answered.is_(None), last_unanswered > last_answered))
    still_to_revise = and_(last_revision.is_not(None), or_(last_correct.is_(None), last_revision > last_correct))
    same_question = func.md5(func.lower(func.btrim(ChatRecord.question, " \t\r\n")))
    statement = (
        select(
            func.min(func.btrim(ChatRecord.question, " \t\r\n")).label("question"),
            case((still_unanswered, "no_answer"), else_="needs_revision").label("gap_reason"),
            func.count().label("ask_count"),
            func.max(asked).label("last_asked_at"),
            ChatRecord.project_id,
            func.min(Project.name).label("project_name"),
        )
        .join(Project, Project.id == ChatRecord.project_id)
        .where(
            ChatRecord.deleted_at.is_(None),
            ChatRecord.scope_mode.is_distinct_from("document_staging"),
            ~select(ValidationRunItem.id).where(ValidationRunItem.chat_record_id == ChatRecord.id).exists(),
        )
        .group_by(ChatRecord.project_id, same_question)
        .having(or_(still_unanswered, still_to_revise))
        .order_by(func.count().desc(), func.max(asked).desc(), ChatRecord.project_id, same_question)
    )
    if project_ids is not None:
        statement = statement.where(ChatRecord.project_id.in_(project_ids))
    if date_from:
        statement = statement.where(asked >= date_from)
    if date_to:
        statement = statement.where(asked <= date_to)
    return statement
