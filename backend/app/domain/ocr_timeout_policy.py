"""Versioned PDF OCR budgets and content-free diagnostic metadata."""
from __future__ import annotations

from dataclasses import dataclass
import re
from time import monotonic

from app.core.errors import AppError


SPLIT_POLICY = "split-v1"
PAGE_KEY = "ocr_page_timeout_seconds"
DOCUMENT_KEY = "ocr_document_timeout_seconds"
ERROR_KINDS = frozenset({"page_timeout", "document_timeout", "token_budget_exhausted",
    "connection_error", "tls_error", "provider_rejected", "invalid_response", "unknown"})
PHASES = frozenset({"connect", "read", "write", "pool", "response", "unknown"})
_NUMERIC_FIELDS = frozenset({"physical_page", "config_version", "page_timeout_seconds",
    "document_timeout_seconds", "effective_request_timeout_ms", "page_elapsed_ms",
    "document_elapsed_ms", "remaining_document_ms"})


def safe_provider_error(details: object) -> dict[str, object]:
    if not isinstance(details, dict):
        return {}
    result: dict[str, object] = {}
    status = details.get("status_code")
    if type(status) is int and 100 <= status <= 599:
        result["status_code"] = status
    for key in ("type", "code", "param"):
        value = details.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:\[\]-]{1,160}", value):
            if not value.lower().startswith(("sk-", "bearer", "eyj")):
                result[key] = value
    return result


def safe_diagnostics(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, object] = {}
    for key in _NUMERIC_FIELDS:
        number = value.get(key)
        if type(number) is int and 0 <= number <= 2**63 - 1:
            result[key] = number
    if value.get("policy") in (SPLIT_POLICY, "legacy"):
        result["policy"] = value["policy"]
    if isinstance(value.get("error_kind"), str) and value["error_kind"] in ERROR_KINDS:
        result["error_kind"] = value["error_kind"]
    if isinstance(value.get("phase"), str) and value["phase"] in PHASES:
        result["phase"] = value["phase"]
    if type(value.get("attempted")) is bool:
        result["attempted"] = value["attempted"]
    return result


def diagnostic_error(code: str, message: str, *, kind: str, phase: str = "unknown",
                     attempted: bool = False, status_code: int = 503) -> AppError:
    error = AppError(code, message, status_code=status_code)
    error.ocr_diagnostics = safe_diagnostics({"error_kind": kind, "phase": phase, "attempted": attempted})
    return error


@dataclass(frozen=True)
class OCRRequestWindow:
    started: float
    deadline: float
    timeout_kind: str

    def remaining(self) -> float:
        return max(0.0, self.deadline - monotonic())

    def check(self, *, attempted: bool) -> None:
        if self.remaining() <= 0:
            raise diagnostic_error("ocr_adapter_unavailable" if attempted else "ocr_pdf_budget_exhausted",
                "PDF OCR request deadline expired", kind=self.timeout_kind, attempted=attempted,
                status_code=503 if attempted else 422)


