from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from app.api.schemas import ProjectChatCitation
from app.core.config import Settings, get_settings
from app.integrations.provider_http import ProviderRejectedError, ProviderUnavailableError, post_provider_json, provider_async_client, verify_tls_setting
from app.core.dependency_log import AI_MODEL, report_failure, report_status
from app.core.errors import AppError
from app.domain.model_credentials import resolve_model_credential
from app.db.models import AIModel
from app.domain.system_prompts import SystemPromptResolution, backend_default_prompt, no_answer_message


PROMPT_VERSION = "rag-provider-v1"


@dataclass(frozen=True)
class AIProviderResult:
    answer: str
    prompt_version: str
    token_usage: dict[str, Any] | None = None
    system_prompt_source: str | None = None
    system_prompt_version_id: UUID | None = None
    system_prompt_content_hash: str | None = None
    system_prompt_layers: list[dict[str, Any]] | None = None


@dataclass(frozen=True)
class AIProviderStreamChunk:
    text: str = ""
    token_usage: dict[str, Any] | None = None


@dataclass(frozen=True)
class AIProviderStream:
    chunks: AsyncIterator[AIProviderStreamChunk]
    prompt_version: str
    system_prompt_source: str | None = None
    system_prompt_version_id: UUID | None = None
    system_prompt_content_hash: str | None = None
    system_prompt_layers: list[dict[str, Any]] | None = None


@dataclass(frozen=True)
class AIJudgeResult:
    score: float | None
    reason: str
    token_usage: dict[str, Any] | None = None
    system_prompt_source: str | None = None
    system_prompt_version_id: UUID | None = None
    system_prompt_content_hash: str | None = None
    system_prompt_layers: list[dict[str, Any]] | None = None


def generate_rag_answer(
    *,
    question: str,
    citations: list[ProjectChatCitation],
    model: AIModel | None,
    settings: Settings | None = None,
    system_prompt: SystemPromptResolution | None = None,
    history: list[tuple[str, str]] | None = None,
) -> AIProviderResult:
    resolved_prompt = system_prompt or backend_default_prompt("Chat")
    if not citations:
        # CHG-510 PRMT510-004: no model call; the reply follows the question's language.
        return _provider_result(answer=no_answer_message(question), token_usage=None, system_prompt=resolved_prompt)
    if model is None:
        raise AppError("model_configuration_required", "An active Chat Model is required to generate an answer", status_code=409)
    prompt = _build_citation_bound_prompt(question, citations, resolved_prompt.content, history)
    payload, answer_of, usage = _invoke_chat_provider(model, prompt, settings or get_settings(), unsupported="Chat Model provider is not supported for RAG generation")
    return _provider_result(answer=answer_of(payload), token_usage=usage, system_prompt=resolved_prompt)


def stream_rag_answer(
    *,
    question: str,
    citations: list[ProjectChatCitation],
    model: AIModel | None,
    settings: Settings | None = None,
    system_prompt: SystemPromptResolution | None = None,
    history: list[tuple[str, str]] | None = None,
) -> AIProviderStream:
    resolved_prompt = system_prompt or backend_default_prompt("Chat")
    if not citations:
        async def no_answer() -> AsyncIterator[AIProviderStreamChunk]:
            yield AIProviderStreamChunk(text=no_answer_message(question))

        chunks = no_answer()
    else:
        if model is None:
            raise AppError("model_configuration_required", "An active Chat Model is required to generate an answer", status_code=409)
        messages = _build_citation_bound_prompt(question, citations, resolved_prompt.content, history)
        chunks = _stream_provider(model, messages, settings or get_settings())
    return AIProviderStream(
        chunks=chunks,
        prompt_version=PROMPT_VERSION,
        system_prompt_source=resolved_prompt.source,
        system_prompt_version_id=resolved_prompt.version_id,
        system_prompt_content_hash=resolved_prompt.content_hash,
        system_prompt_layers=resolved_prompt.metadata(),
    )


async def _stream_provider(model: AIModel, messages: list[dict[str, str]], settings: Settings) -> AsyncIterator[AIProviderStreamChunk]:
    provider = model.provider.strip().lower()
    config = model.config or {}
    headers = _auth_headers(model, settings)
    if provider == "openai":
        body: dict[str, Any] = _openai_responses_body(model, messages, settings, stream=True)
        async for chunk in _stream_sse_json(_openai_responses_url(config.get("base_url") or model.endpoint), body, headers, model, "responses"):
            yield chunk
        return
    if provider in {"vllm", "custom"}:
        base_url = _string(config.get("base_url") or model.endpoint).rstrip("/")
        if not base_url:
            raise AppError("model_endpoint_required", "Chat Model endpoint is required", status_code=422)
        body = {
            "model": _model_name(model),
            "messages": messages,
            "temperature": _float(config.get("temperature"), default=0.1),
            "max_tokens": _int(config.get("max_tokens"), default=1024),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        async for chunk in _stream_sse_json(f"{base_url}/chat/completions", body, headers, model, "openai-chat"):
            yield chunk
        return
    if provider == "ollama":
        base_url = _string(config.get("base_url") or model.endpoint).rstrip("/")
        if not base_url:
            raise AppError("model_endpoint_required", "Ollama Chat Model endpoint is required", status_code=422)
        body = {"model": _model_name(model), "messages": messages, "stream": True}
        options = {key: config[key] for key in ("temperature", "top_p", "num_predict") if key in config}
        if options:
            body["options"] = options
        async for chunk in _stream_ndjson(f"{base_url}/api/chat", body, {}, model):
            yield chunk
        return
    if provider == "gemini":
        base_url = _string(config.get("base_url") or model.endpoint or settings.provider_gemini_base_url).rstrip("/")
        headers = _gemini_headers(model, settings)
        body = {
            "systemInstruction": {"parts": [{"text": messages[0]["content"]}]},
            "contents": _gemini_contents(messages),
            "generationConfig": {"temperature": _float(config.get("temperature"), default=0.1), "maxOutputTokens": _int(config.get("max_tokens"), default=1024)},
        }
        url = f"{base_url}/models/{urllib.parse.quote(_model_name(model), safe='')}:streamGenerateContent?alt=sse"
        async for chunk in _stream_sse_json(url, body, headers, model, "gemini"):
            yield chunk
        return
    if provider in {"claude", "anthropic"}:
        base_url = _string(config.get("base_url") or model.endpoint or settings.provider_anthropic_base_url).rstrip("/")
        headers["anthropic-version"] = _string(config.get("anthropic_version") or settings.provider_anthropic_version)
        body = {
            "model": _model_name(model),
            "system": messages[0]["content"],
            "messages": _conversation_messages(messages),
            "temperature": _float(config.get("temperature"), default=0.1),
            "max_tokens": _int(config.get("max_tokens"), default=1024),
            "stream": True,
        }
        async for chunk in _stream_sse_json(f"{base_url}/messages", body, headers, model, "anthropic"):
            yield chunk
        return
    raise AppError("model_provider_unsupported", "Chat Model provider is not supported for RAG generation", status_code=422, details={"provider": model.provider})


async def _stream_sse_json(url: str, body: dict[str, Any], headers: dict[str, str], model: AIModel, protocol: str) -> AsyncIterator[AIProviderStreamChunk]:
    config = model.config or {}
    try:
        # CHG-575 PERF575-005: the loop's shared keep-alive client (proxy from the environment, fixed CA bundle).
        client = provider_async_client(_verify_tls(config))
        async with client.stream("POST", url, json=body, headers=headers, timeout=_timeout(config)) as response:
            if response.status_code >= 400:
                report_status(AI_MODEL, "chat", response.status_code, normal=frozenset())
                raise AppError("model_invocation_failed", "Chat Model provider rejected the request", status_code=502, details={"status_code": response.status_code})
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError as exc:
                    report_failure(AI_MODEL, "chat", exc)
                    raise AppError("model_stream_invalid", "Chat Model stream returned invalid JSON", status_code=502) from exc
                text, usage = _stream_payload(protocol, payload)
                if text or usage:
                    yield AIProviderStreamChunk(text=text, token_usage=usage)
    except AppError:
        raise
    except (httpx.HTTPError, TimeoutError) as exc:
        report_failure(AI_MODEL, "chat", exc)
        raise AppError("model_provider_unavailable", "Chat Model provider is unavailable", status_code=503) from exc


async def _stream_ndjson(url: str, body: dict[str, Any], headers: dict[str, str], model: AIModel) -> AsyncIterator[AIProviderStreamChunk]:
    config = model.config or {}
    try:
        # CHG-575 PERF575-005: the loop's shared keep-alive client (proxy from the environment, fixed CA bundle).
        client = provider_async_client(_verify_tls(config))
        async with client.stream("POST", url, json=body, headers=headers, timeout=_timeout(config)) as response:
            if response.status_code >= 400:
                report_status(AI_MODEL, "chat", response.status_code, normal=frozenset())
                raise AppError("model_invocation_failed", "Chat Model provider rejected the request", status_code=502, details={"status_code": response.status_code})
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError as exc:
                    report_failure(AI_MODEL, "chat", exc)
                    raise AppError("model_stream_invalid", "Chat Model stream returned invalid JSON", status_code=502) from exc
                message = payload.get("message") if isinstance(payload.get("message"), dict) else {}
                usage = _ollama_usage(payload) if payload.get("done") else None
                text = str(message.get("content") or "")
                if text or usage:
                    yield AIProviderStreamChunk(text=text, token_usage=usage)
    except AppError:
        raise
    except (httpx.HTTPError, TimeoutError) as exc:
        report_failure(AI_MODEL, "chat", exc)
        raise AppError("model_provider_unavailable", "Chat Model provider is unavailable", status_code=503) from exc


def _stream_payload(protocol: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    if protocol == "openai-chat":
        choices = payload.get("choices") or []
        delta = choices[0].get("delta", {}) if choices and isinstance(choices[0], dict) else {}
        return str(delta.get("content") or ""), payload.get("usage")
    if protocol == "responses":
        event_type = str(payload.get("type") or "")
        if event_type == "response.output_text.delta":
            return str(payload.get("delta") or ""), None
        response = payload.get("response") if isinstance(payload.get("response"), dict) else {}
        return "", response.get("usage") if event_type == "response.completed" else None
    if protocol == "gemini":
        candidates = payload.get("candidates") or []
        content = candidates[0].get("content", {}) if candidates and isinstance(candidates[0], dict) else {}
        parts = content.get("parts") or []
        text = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
        return text, payload.get("usageMetadata")
    if protocol == "anthropic":
        delta = payload.get("delta") if isinstance(payload.get("delta"), dict) else {}
        return str(delta.get("text") or ""), delta.get("usage") or payload.get("usage")
    return "", None


def evaluate_rag_answer(
    *,
    question: str,
    answer: str | None,
    expected_answer: str | None,
    expected_keywords: list | None,
    citations: list[ProjectChatCitation],
    model: AIModel,
    settings: Settings | None = None,
    system_prompt: SystemPromptResolution | None = None,
    history: list[tuple[str, str]] | None = None,
) -> AIJudgeResult:
    resolved_prompt = system_prompt or backend_default_prompt("Judge")
    prompt = _build_judge_prompt(question=question, answer=answer, expected_answer=expected_answer, expected_keywords=expected_keywords, citations=citations, system_prompt=resolved_prompt.content, history=history)
    payload, answer_of, usage = _invoke_chat_provider(model, prompt, settings or get_settings(), unsupported="Judge Model provider is not supported")
    return _judge_result(answer_of(payload), usage, resolved_prompt)


def generate_knowledge_tags(
    *,
    text: str,
    model: AIModel,
    max_tags: int = 5,
    settings: Settings | None = None,
    system_prompt: SystemPromptResolution | None = None,
    allow_empty: bool = False,
) -> AIProviderResult:
    # Without a resolved prompt, the built-in Tagging layers apply.
    resolved_prompt = system_prompt or backend_default_prompt("Tagging")  # CHG-510 PRMT510-001
    trimmed = text.strip()
    if not trimmed:
        raise AppError("tagging_text_required", "Text is required for auto tagging", status_code=422)
    prompt = _build_tagging_prompt(trimmed, max_tags, resolved_prompt.content, allow_empty=allow_empty)
    payload, answer_of, usage = _invoke_chat_provider(model, prompt, settings or get_settings(), unsupported="Tagging Model provider is not supported for auto tagging")
    return _provider_result(answer=json.dumps(_parse_tag_result(answer_of(payload), allow_empty=allow_empty), ensure_ascii=False), token_usage=usage, system_prompt=resolved_prompt)


def _invoke_chat_provider(model: AIModel, prompt: list[dict[str, str]], settings: Settings, *, unsupported: str) -> tuple[dict[str, Any], Callable[[dict[str, Any]], str], dict[str, Any] | None]:
    """Send one non-streaming Chat/Judge request with the model's real request assembly.

    CHG-425 FIX425-005: the OpenAI provider always uses the Responses API; the
    Chat Completions-compatible path is only for vLLM and Custom providers.
    """
    provider = model.provider.strip().lower()
    if provider == "openai":
        payload = _invoke_openai_responses(model, prompt, settings)
        return payload, _openai_responses_answer, payload.get("usage")
    if provider in {"vllm", "custom"}:
        payload = _invoke_openai_compatible(model, prompt, settings)
        return payload, _openai_answer, payload.get("usage")
    if provider == "ollama":
        payload = _invoke_ollama(model, prompt, settings)
        return payload, _ollama_answer, _ollama_usage(payload)
    if provider == "gemini":
        payload = _invoke_gemini(model, prompt, settings)
        return payload, _gemini_answer, _gemini_usage(payload)
    if provider in {"claude", "anthropic"}:
        payload = _invoke_claude(model, prompt, settings)
        return payload, _claude_answer, _claude_usage(payload)
    raise AppError("model_provider_unsupported", unsupported, status_code=422, details={"provider": model.provider})


QUERY_REWRITE_SYSTEM_PROMPT = (
    "You rewrite the user's latest follow-up question into one standalone search question for a "
    "document search engine. Use the earlier conversation only to resolve references such as "
    "pronouns, omitted subjects or 'what about'. Keep the language of the latest question. Do not "
    "answer it, add facts, or explain. Reply with the rewritten question only."
)


def rewrite_follow_up_question(model: AIModel, history: list[tuple[str, str]], question: str, settings: Settings | None = None) -> tuple[str, dict[str, Any] | None]:
    """CHG-435 MTURN435-005 / D435-02: standalone search question from a follow-up (fixed prompt)."""
    earlier = "\n\n".join(f"User: {asked}\nAssistant: {answered}" for asked, answered in history)
    prompt = [
        {"role": "system", "content": QUERY_REWRITE_SYSTEM_PROMPT},
        {"role": "user", "content": f"Earlier conversation:\n{earlier}\n\nLatest question:\n{question.strip()}"},
    ]
    payload, answer_of, usage = _invoke_chat_provider(model, prompt, settings or get_settings(), unsupported="Chat Model provider is not supported for question rewriting")
    rewritten = " ".join(str(answer_of(payload) or "").split())
    if not rewritten:
        raise AppError("query_rewrite_empty", "The Chat Model returned an empty rewritten question", status_code=502)
    return rewritten[:4000], usage


PROBE_PROMPT = [
    {"role": "system", "content": "This is a NomoSmart connection test. Reply with the single word OK."},
    {"role": "user", "content": "OK"},
]


def probe_chat_invocation(model: AIModel, settings: Settings) -> dict[str, Any] | None:
    """CHG-425 FIX425-001: send one minimal real request through the production assembly.

    The answer is neither checked nor kept; a 2xx response proves the request is accepted.
    Only the output cap differs, taken from NOMOSMART_PROVIDER_PROBE_MAX_OUTPUT_TOKENS.
    """
    cap = settings.provider_probe_max_output_tokens
    config = dict(model.config or {})
    config.update({"max_output_tokens": cap, "max_tokens": cap})
    if model.provider.strip().lower() == "ollama":
        config["num_predict"] = cap
    probe_model = AIModel(id=model.id, name=model.name, model_type=model.model_type, provider=model.provider,
        endpoint=model.endpoint, api_key_encrypted=model.api_key_encrypted, api_key_secret_ref=model.api_key_secret_ref,
        is_active=model.is_active, is_default=False, config=config, config_version=model.config_version)
    _payload, _answer_of, usage = _invoke_chat_provider(probe_model, PROBE_PROMPT, settings, unsupported="Chat Model provider is not supported")
    return usage


def _provider_result(*, answer: str, token_usage: dict[str, Any] | None, system_prompt: SystemPromptResolution) -> AIProviderResult:
    return AIProviderResult(
        answer=answer,
        prompt_version=PROMPT_VERSION,
        token_usage=token_usage,
        system_prompt_source=system_prompt.source,
        system_prompt_version_id=system_prompt.version_id,
        system_prompt_content_hash=system_prompt.content_hash,
        system_prompt_layers=system_prompt.metadata(),
    )


def _build_tagging_prompt(text: str, max_tags: int, system: str, *, allow_empty: bool = False) -> list[dict[str, str]]:
    empty_rule = "；若內容沒有明確重點，請輸出空 JSON 陣列 []" if allow_empty else ""
    user = (
        f"請為以下知識內容產生最多 {max_tags} 個精簡標籤。\n"
        f"規則：只輸出 JSON 陣列；每個元素是 2 到 24 字的標籤文字；不要輸出說明{empty_rule}。\n\n"
        f"內容：\n{text[:12000]}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _parse_tag_result(content: str, *, allow_empty: bool = False) -> list[str]:
    raw = content.strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\[[\s\S]*\]", raw)
        if not match:
            raise AppError("tagging_response_invalid", "Tagging response did not contain a JSON array", status_code=502) from None
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise AppError("tagging_response_invalid", "Tagging response JSON is invalid", status_code=502) from exc
    if not isinstance(parsed, list):
        raise AppError("tagging_response_invalid", "Tagging response must be a JSON array", status_code=502)
    tags: list[str] = []
    for item in parsed:
        text = str(item).strip()
        if text and text not in tags:
            tags.append(text[:80])
    if not tags and not allow_empty:
        raise AppError("tagging_response_empty", "Tagging response did not contain tags", status_code=502)
    return tags


def _build_citation_bound_prompt(question: str, citations: list[ProjectChatCitation], system: str, history: list[tuple[str, str]] | None = None) -> list[dict[str, str]]:
    sources = []
    for index, citation in enumerate(citations, start=1):
        context = (citation.generation_text or citation.excerpt or "").strip()
        if not context:
            continue
        title = citation.title or f"Document {citation.document_id}"
        heading = " > ".join(citation.heading_path)
        heading_line = f"\nsection={heading}" if heading else ""
        sources.append(f"[{index}] {title}\nversion={citation.document_version_id}\nchunk={citation.chunk_id}{heading_line}\ncontent={context}")
    if not sources:
        raise AppError("retrieval_excerpt_required", "Retrieved citations do not contain answerable excerpts", status_code=409)
    # The reminder comes after the sources: smaller models otherwise answer in the language of the sources.
    user = ("Question:\n" + question.strip() + "\n\nPublished sources:\n" + "\n\n".join(sources)
            + "\n\nReply in the language of the question, not of the sources.")
    earlier: list[dict[str, str]] = []
    for previous_question, previous_answer in history or []:
        earlier += [{"role": "user", "content": previous_question}, {"role": "assistant", "content": previous_answer}]
    return [{"role": "system", "content": system}, *earlier, {"role": "user", "content": user}]


def _judge_citation_line(citation: ProjectChatCitation) -> str:
    # CHG-483 JUDGESEC483-001: Judge sees the same section heading the answer was generated with.
    heading = " > ".join(part.strip() for part in citation.heading_path if part and part.strip())
    section = f" [section: {heading}]" if heading else ""
    return f"- {citation.title or citation.chunk_id}{section}: {(citation.excerpt or '').strip()}"


def _build_judge_prompt(*, question: str, answer: str | None, expected_answer: str | None, expected_keywords: list | None, citations: list[ProjectChatCitation], system_prompt: str, history: list[tuple[str, str]] | None = None) -> list[dict[str, str]]:
    citation_text = "\n".join(_judge_citation_line(citation) for citation in citations if citation.excerpt)
    keywords = ", ".join(str(item) for item in expected_keywords or [])
    user = (
        f"Question: {question}\n"
        f"Answer: {answer or ''}\n"
        f"Expected answer: {expected_answer or ''}\n"
        f"Expected keywords: {keywords}\n"
        f"Citations:\n{citation_text}\n"
        "Evaluate whether the answer is grounded in citations and satisfies the expectation."
    )
    if history:
        # CHG-436 MTVAL436-006: a follow-up is judged with the conversation it continues.
        earlier = "\n".join(f"User: {asked}\nAssistant: {answered}" for asked, answered in history)
        user = f"Earlier conversation (oldest first):\n{earlier}\n\n{user}"
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user}]


# CHG-435 MTURN435-006: messages are [system, (user, assistant)*, user]. A single-turn
# request (system + one user message) is sent exactly as before CHG-435.
def _conversation_messages(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    return [{"role": message["role"], "content": message["content"]} for message in messages[1:]]


def _openai_responses_input(messages: list[dict[str, str]]) -> str | list[dict[str, str]]:
    return messages[1]["content"] if len(messages) == 2 else _conversation_messages(messages)


def _gemini_contents(messages: list[dict[str, str]]) -> list[dict[str, Any]]:
    return [{"role": "model" if message["role"] == "assistant" else "user", "parts": [{"text": message["content"]}]} for message in messages[1:]]


def _invoke_openai_compatible(model: AIModel, messages: list[dict[str, str]], settings: Settings) -> dict[str, Any]:
    config = model.config or {}
    base_url = _string(config.get("base_url") or model.endpoint).rstrip("/")
    if not base_url:
        raise AppError("model_endpoint_required", "Chat Model endpoint is required", status_code=422)
    body = {
        "model": _model_name(model),
        "messages": messages,
        "temperature": _float(config.get("temperature"), default=0.1),
        "max_tokens": _int(config.get("max_tokens"), default=1024),
    }
    return _post_json(
        f"{base_url}/chat/completions",
        body,
        headers=_auth_headers(model, settings),
        timeout_seconds=_timeout(config),
        verify_tls=_verify_tls(config),
    )


def _invoke_openai_responses(model: AIModel, messages: list[dict[str, str]], settings: Settings) -> dict[str, Any]:
    config = model.config or {}
    url = _openai_responses_url(config.get("base_url") or model.endpoint)
    body = _openai_responses_body(model, messages, settings, stream=False)
    return _post_json(
        url,
        body,
        headers=_auth_headers(model, settings),
        timeout_seconds=_timeout(config),
        verify_tls=_verify_tls(config),
    )


def _openai_responses_body(model: AIModel, messages: list[dict[str, str]], settings: Settings, *, stream: bool) -> dict[str, Any]:
    """One request body for streamed and non-streamed OpenAI answers (CHG-516 FIX516-004)."""
    config = model.config or {}
    body: dict[str, Any] = {
        "model": _model_name(model),
        "instructions": messages[0]["content"],
        "input": _openai_responses_input(messages),
        "max_output_tokens": _openai_max_output_tokens(config, settings),
    }
    temperature = config.get("temperature")
    if temperature is not None:
        body["temperature"] = _float(temperature, default=0.1)
    if stream:
        body["stream"] = True
    return body


def _gemini_headers(model: AIModel, settings: Settings) -> dict[str, str]:
    """Gemini takes the key only as x-goog-api-key (CHG-516 FIX516-003): Google reads an Authorization
    header as an OAuth token and rejects the call, so it is never sent to Gemini."""
    api_key = _resolve_api_key(model, settings)
    return {"x-goog-api-key": api_key} if api_key else {}


def _openai_max_output_tokens(config: dict[str, Any], settings: Settings) -> int:
    """CHG-425 FIX425-007: model setting first, else the OpenAI typed default."""
    return _int(config.get("max_output_tokens") or config.get("max_tokens"), default=settings.provider_openai_default_max_output_tokens)


def _openai_responses_url(value: object) -> str:
    base_url = _string(value).rstrip("/") or get_settings().provider_openai_base_url
    return base_url if base_url.lower().endswith("/responses") else f"{base_url}/responses"


def _invoke_ollama(model: AIModel, messages: list[dict[str, str]], _settings: Settings) -> dict[str, Any]:
    config = model.config or {}
    base_url = _string(config.get("base_url") or model.endpoint).rstrip("/")
    if not base_url:
        raise AppError("model_endpoint_required", "Ollama Chat Model endpoint is required", status_code=422)
    body = {"model": _model_name(model), "messages": messages, "stream": False}
    options = {key: config[key] for key in ("temperature", "top_p", "num_predict") if key in config}
    if options:
        body["options"] = options
    return _post_json(f"{base_url}/api/chat", body, timeout_seconds=_timeout(config), verify_tls=_verify_tls(config))


def _invoke_gemini(model: AIModel, messages: list[dict[str, str]], settings: Settings) -> dict[str, Any]:
    config = model.config or {}
    model_name = _model_name(model)
    base_url = _string(config.get("base_url") or model.endpoint or settings.provider_gemini_base_url).rstrip("/")
    url = f"{base_url}/models/{urllib.parse.quote(model_name, safe='')}:generateContent"
    headers = _gemini_headers(model, settings)
    body = {
        "systemInstruction": {"parts": [{"text": messages[0]["content"]}]},
        "contents": _gemini_contents(messages),
        "generationConfig": {"temperature": _float(config.get("temperature"), default=0.1), "maxOutputTokens": _int(config.get("max_tokens"), default=1024)},
    }
    return _post_json(url, body, headers=headers, timeout_seconds=_timeout(config), verify_tls=_verify_tls(config))


def _invoke_claude(model: AIModel, messages: list[dict[str, str]], settings: Settings) -> dict[str, Any]:
    config = model.config or {}
    base_url = _string(config.get("base_url") or model.endpoint or settings.provider_anthropic_base_url).rstrip("/")
    headers = _auth_headers(model, settings)
    headers["anthropic-version"] = _string(config.get("anthropic_version") or settings.provider_anthropic_version)
    body = {
        "model": _model_name(model),
        "system": messages[0]["content"],
        "messages": _conversation_messages(messages),
        "temperature": _float(config.get("temperature"), default=0.1),
        "max_tokens": _int(config.get("max_tokens"), default=1024),
    }
    return _post_json(f"{base_url}/messages", body, headers=headers, timeout_seconds=_timeout(config), verify_tls=_verify_tls(config))


def _post_json(
    url: str,
    body: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: int,
    verify_tls: bool,
) -> dict[str, Any]:
    try:
        return post_provider_json(url, body, headers=headers, timeout_seconds=timeout_seconds, verify_tls=verify_tls)
    except ProviderRejectedError as exc:
        raise AppError("model_invocation_failed", "Chat Model provider rejected the request", status_code=502, details={"status_code": exc.status_code}) from exc
    except ProviderUnavailableError as exc:
        raise AppError("model_provider_unavailable", "Chat Model provider is unavailable", status_code=503) from exc


def _auth_headers(model: AIModel, settings: Settings) -> dict[str, str]:
    provider = model.provider.strip().lower()
    api_key = _resolve_api_key(model, settings)
    if not api_key:
        return {}
    if provider in {"claude", "anthropic"}:
        return {"x-api-key": api_key}
    return {"Authorization": f"Bearer {api_key}"}


def _resolve_api_key(model: AIModel, settings: Settings) -> str | None:
    return resolve_model_credential(settings, model)


def _model_name(model: AIModel) -> str:
    value = _string((model.config or {}).get("model_name") or model.name)
    if not value:
        raise AppError("model_name_required", "Chat Model model_name is required", status_code=422)
    return value


def _openai_answer(payload: dict[str, Any]) -> str:
    try:
        return str(payload["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise AppError("model_response_invalid", "Chat Model response did not contain an answer", status_code=502) from exc


def _openai_responses_answer(payload: dict[str, Any]) -> str:
    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    text_parts: list[str] = []
    for output in payload.get("output") or []:
        if not isinstance(output, dict):
            continue
        for content in output.get("content") or []:
            if not isinstance(content, dict):
                continue
            if content.get("type") in {"output_text", "text"} and isinstance(content.get("text"), str):
                text_parts.append(content["text"].strip())
    answer = "\n".join(part for part in text_parts if part).strip()
    if answer:
        return answer
    raise AppError("model_response_invalid", "OpenAI Responses API response did not contain an answer", status_code=502)


def _ollama_answer(payload: dict[str, Any]) -> str:
    try:
        return str(payload["message"]["content"]).strip()
    except (KeyError, TypeError) as exc:
        raise AppError("model_response_invalid", "Ollama response did not contain an answer", status_code=502) from exc


def _gemini_answer(payload: dict[str, Any]) -> str:
    try:
        parts = payload["candidates"][0]["content"]["parts"]
        return "\n".join(str(part.get("text", "")).strip() for part in parts if part.get("text")).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise AppError("model_response_invalid", "Gemini response did not contain an answer", status_code=502) from exc


def _claude_answer(payload: dict[str, Any]) -> str:
    try:
        return "\n".join(str(item.get("text", "")).strip() for item in payload["content"] if item.get("type") == "text").strip()
    except (KeyError, TypeError) as exc:
        raise AppError("model_response_invalid", "Claude response did not contain an answer", status_code=502) from exc


def _judge_result(content: str, token_usage: dict[str, Any] | None, system_prompt: SystemPromptResolution) -> AIJudgeResult:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        # CHG-510 D510-23: like tag parsing, accept one JSON object wrapped in a Markdown code fence or text.
        match = re.search(r"\{[\s\S]*\}", content)
        try:
            parsed = json.loads(match.group(0)) if match else None
        except json.JSONDecodeError:
            parsed = None
        if not isinstance(parsed, dict):
            raise AppError("judge_response_invalid", "Judge Model response did not contain valid JSON", status_code=502) from exc
    if not isinstance(parsed, dict):
        raise AppError("judge_response_invalid", "Judge Model response did not contain valid JSON", status_code=502)
    try:
        score = max(0.0, min(float(parsed.get("score")), 1.0))
    except (TypeError, ValueError) as exc:
        raise AppError("judge_response_invalid", "Judge Model response did not contain a valid score", status_code=502) from exc
    reason = str(parsed.get("reason") or "Judge Model did not provide a reason").strip()
    return AIJudgeResult(
        score=score,
        reason=reason,
        token_usage=token_usage,
        system_prompt_source=system_prompt.source,
        system_prompt_version_id=system_prompt.version_id,
        system_prompt_content_hash=system_prompt.content_hash,
        system_prompt_layers=system_prompt.metadata(),
    )


def _ollama_usage(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: payload[key] for key in ("prompt_eval_count", "eval_count", "total_duration") if key in payload}


def _gemini_usage(payload: dict[str, Any]) -> dict[str, Any] | None:
    usage = payload.get("usageMetadata")
    return usage if isinstance(usage, dict) else None


def _claude_usage(payload: dict[str, Any]) -> dict[str, Any] | None:
    usage = payload.get("usage")
    return usage if isinstance(usage, dict) else None


def _string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value: object, *, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: object, *, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _timeout(config: dict[str, Any]) -> int:
    return max(1, min(_int(config.get("timeout_seconds") or config.get("timeout"), default=60), 300))


def _verify_tls(config: dict[str, Any]) -> bool:
    return verify_tls_setting(config)
