"""CHG-445 ROUTE445-001/003: decide whether a published-scope question asks about document references.

The project's Chat model receives the question and the titles of the published documents inside this authorized
scope, and answers with JSON: an intent (`referenced_by`, `references` or `none`) and the titles it refers to. Only
listed titles are accepted. CHG-450 SUBQ450-001: the same answer lists sub-questions when the question asks several
separately answerable things (no extra model call). Any failure (provider error, 10 second timeout, malformed answer) yields `none`, so the
question is answered the usual way; every attempt is recorded as `question_routing` model usage.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from time import perf_counter
from uuid import UUID

from app.core.errors import AppError, error_code
from app.db.models import AIModel

PROMPT_VERSION = "reference-routing-v3"  # CHG-446: supersede intents; CHG-450: sub-questions
TIMEOUT_SECONDS = 10
MAX_TITLES = 300
MAX_SUBQUESTION_LENGTH = 500
INTENTS = {"referenced_by", "references", "supersedes", "superseded_by", "none"}
SYSTEM_PROMPT = """You classify one question asked to a document knowledge base. Do not answer it.
Decide whether the question asks about relations between documents:
- "referenced_by": which documents cite, refer to, are based on, or apply a named document.
- "references": which documents a named document cites, refers to, or is based on.
- "supersedes": which earlier documents or rules a named document replaces, supersedes or repeals.
- "superseded_by": which document replaced, superseded or repealed a named (often older) document.
- "none": anything else, including questions about document content, effects or who is affected.
Choose the named documents from the provided title list when they are listed; an abbreviation or short name may match a
listed title. A named document that is not in the list goes to "other_names" exactly as written in the question.
If the question is not about these relations, use "none".
Reply with JSON only: {"intent": "...", "documents": ["<exact listed title>", ...], "other_names": ["<name>", ...]}"""
# CHG-450 SUBQ450-001: appended only when splitting is enabled.
SUBQUESTION_PROMPT = """
Separately, if the question asks two or more things that can be answered on their own, list each as a short standalone
search question in the language of the question in "sub_questions" (at most {max_sub}); otherwise use [].
Then reply with JSON only: {{"intent": "...", "documents": [...], "other_names": [...], "sub_questions": ["...", ...]}}"""


@dataclass
class RoutingDecision:
    intent: str = "none"
    document_ids: list[UUID] = field(default_factory=list)
    status: str = "skipped"
    other_names: list[str] = field(default_factory=list)  # CHG-446: named documents not in the system
    # Standalone sub-questions, each searched separately.
    sub_questions: list[str] = field(default_factory=list)  # CHG-450 SUBQ450-001


def _shortlist(question: str, titles: list[str]) -> list[str]:
    if len(titles) <= MAX_TITLES:
        return titles
    chars = set(question)
    return sorted(titles, key=lambda title: (-len(chars.intersection(title)), title))[:MAX_TITLES]


def _sub_questions(data: dict, question: str, max_sub: int) -> list[str]:
    """SUBQ450-003: drop empty, overlong and duplicate items and the question itself; keep at most `max_sub`."""
    items = data.get("sub_questions")
    if not isinstance(items, list) or max_sub < 1:
        return []
    seen = {" ".join(question.split())}
    result: list[str] = []
    for item in items:
        text = " ".join(item.split()) if isinstance(item, str) else ""
        if not text or len(text) > MAX_SUBQUESTION_LENGTH or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= max_sub:
            break
    return result


def _parse(content: str, allowed: dict[str, UUID], question: str = "", max_sub: int = 0) -> RoutingDecision:
    text = re.sub(r"^```(?:json)?|```$", "", (content or "").strip(), flags=re.MULTILINE).strip()
    data = json.loads(text)
    intent = data.get("intent") if isinstance(data, dict) else None
    names = data.get("documents") if isinstance(data, dict) else None
    if intent not in INTENTS or not isinstance(names, list):
        raise ValueError("routing answer is malformed")
    ids = list(dict.fromkeys(allowed[name] for name in names if isinstance(name, str) and name in allowed))
    others = data.get("other_names") or []
    others = [name.strip()[:200] for name in others if isinstance(name, str) and name.strip()][:5] if isinstance(others, list) else []
    subs = _sub_questions(data, question, max_sub)
    if intent == "superseded_by" and (ids or others):
        return RoutingDecision(intent, ids, "success", others, subs)
    if intent == "none" or not ids:
        return RoutingDecision("none", [], "success", [], subs)
    return RoutingDecision(intent, ids, "success", [], subs)


def classify_question(*, model: AIModel, question: str, documents: dict[str, UUID], settings, source_channel: str,
                      project_id: UUID, actor_user_id: UUID | None, max_sub_questions: int = 0) -> RoutingDecision:
    from app.domain.ai_provider import _invoke_chat_provider
    from app.domain.model_usage import record_question_routing_usage
    if not documents or not question.strip():
        return RoutingDecision()
    titles = _shortlist(question, sorted(documents))
    system = SYSTEM_PROMPT + (SUBQUESTION_PROMPT.format(max_sub=max_sub_questions) if max_sub_questions >= 1 else "")
    prompt = [{"role": "system", "content": system},
              {"role": "user", "content": "Titles:\n" + "\n".join(f"- {title}" for title in titles) + f"\n\nQuestion:\n{question.strip()[:4000]}"}]
    # Same model and credentials, but a short timeout so routing never delays an answer for long.
    probe = AIModel(**{column.key: getattr(model, column.key) for column in AIModel.__table__.columns})
    probe.config = {**(model.config or {}), "timeout_seconds": TIMEOUT_SECONDS}
    started = perf_counter()
    try:
        payload, answer_of, usage = _invoke_chat_provider(probe, prompt, settings, unsupported="Chat Model provider is not supported for question routing")
        decision = _parse(answer_of(payload), {title: documents[title] for title in titles}, question, max_sub_questions)
    except (AppError, ValueError, TypeError, KeyError) as exc:
        record_question_routing_usage(model=model, source_channel=source_channel, status="failed",
                                      error_code=error_code(exc, "question_routing_invalid_answer"),
                                      latency_ms=int((perf_counter() - started) * 1000), project_id=project_id,
                                      actor_user_id=actor_user_id, prompt_version=PROMPT_VERSION)
        return RoutingDecision(status="failed")
    record_question_routing_usage(model=model, source_channel=source_channel, status="success", token_usage=usage,
                                  latency_ms=int((perf_counter() - started) * 1000), project_id=project_id,
                                  actor_user_id=actor_user_id, prompt_version=PROMPT_VERSION)
    return decision
