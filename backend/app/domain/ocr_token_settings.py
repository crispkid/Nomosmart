"""Versioned OCR output budgets; legacy page snapshots remain readable.

Two policies live here. `output-v1` (OCRTokenSettings: per-page and per-document output tokens) belongs to the
retired page-image OCR path; its snapshots are only read back to show older runs (documents route). The current
`output-document-v2` (NativeOCRTokenSettings: per-request and per-document output tokens) is loaded from
system_parameters when a native PDF OCR job is created (document_imports), frozen into the version's OCR snapshot,
and re-validated from it by ocr_native. Each snapshot carries a content hash, so a tampered or mixed snapshot is
rejected. system routes and system_parameter_store use these types to show and update the settings.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from sqlalchemy import select

from app.core.errors import AppError
from app.db.models import SystemParameter

PAGE_KEY = "ocr_page_max_output_tokens"
DOCUMENT_KEY = "ocr_document_max_tokens"
KEYS = (PAGE_KEY, DOCUMENT_KEY)
POLICY = "output-v1"
SNAPSHOT_KEYS = (*KEYS, "ocr_token_budget_basis", "ocr_token_budget_policy", "ocr_token_settings_hash")
MAXIMUM = 2147483647


@dataclass(frozen=True)
class OCRTokenSettings:
    page: int
    document: int

    def __post_init__(self):
        if (type(self.page) is not int or type(self.document) is not int
                or not 1 <= self.page <= self.document <= MAXIMUM):
            raise AppError("ocr_token_settings_invalid", "OCR output settings are invalid", status_code=422)

    @property
    def content_hash(self):
        body = {PAGE_KEY: self.page, DOCUMENT_KEY: self.document,
                "ocr_token_budget_basis": "output", "ocr_token_budget_policy": POLICY}
        return sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def snapshot(self):
        return {PAGE_KEY: self.page, DOCUMENT_KEY: self.document,
                "ocr_token_budget_basis": "output", "ocr_token_budget_policy": POLICY,
                "ocr_token_settings_hash": self.content_hash}

    def request_limit(self, remaining):
        if type(remaining) is not int or remaining <= 0:
            raise AppError("ocr_document_output_budget_exhausted", "OCR document output budget is exhausted", status_code=422)
        return min(self.page, remaining)


def from_snapshot(snapshot):
    """Read an `output-v1` snapshot: None if it has no budget keys at all, an error if it has only some of them."""
    if not any(key in snapshot for key in SNAPSHOT_KEYS):
        return None  # Existing paid/historical work retains its original policy.
    if (not all(key in snapshot for key in SNAPSHOT_KEYS)
            or snapshot["ocr_token_budget_basis"] != "output"
            or snapshot["ocr_token_budget_policy"] != POLICY):
        raise AppError("ocr_token_settings_invalid", "OCR output snapshot is invalid", status_code=409)
    values = OCRTokenSettings(snapshot[PAGE_KEY], snapshot[DOCUMENT_KEY])
    if snapshot["ocr_token_settings_hash"] != values.content_hash:
        raise AppError("ocr_token_settings_invalid", "OCR output snapshot is invalid", status_code=409)
    return values


def from_rows(rows, *, defaults=False):
    by_key = {row.key: row for row in rows if row.key in KEYS}
    if set(by_key) != set(KEYS):
        raise AppError("ocr_token_settings_missing", "OCR output settings must be initialized", status_code=503)
    if any(row.value_type != "integer" or row.unit != "output_tokens" for row in by_key.values()):
        raise AppError("ocr_token_settings_invalid", "OCR output setting metadata is invalid", status_code=503)
    field = "default_value" if defaults else "value"
    return OCRTokenSettings(getattr(by_key[PAGE_KEY], field), getattr(by_key[DOCUMENT_KEY], field))


def load_settings(session):
    rows = list(session.scalars(select(SystemParameter).where(SystemParameter.key.in_(KEYS))
        .order_by(SystemParameter.key).execution_options(populate_existing=True)))
    return from_rows(rows)


# Native PDF OCR (output-document-v2): the per-page key is replaced by a per-request key; the document budget is shared.
REQUEST_KEY = "ocr_request_max_output_tokens"
NATIVE_KEYS = (REQUEST_KEY, DOCUMENT_KEY)
NATIVE_POLICY = "output-document-v2"
NATIVE_SNAPSHOT_KEYS = (*NATIVE_KEYS, "ocr_token_budget_basis", "ocr_token_budget_policy", "ocr_token_settings_hash")


@dataclass(frozen=True)
class NativeOCRTokenSettings:
    request: int
    document: int

    def __post_init__(self):
        if (type(self.request) is not int or type(self.document) is not int
                or not 1 <= self.request <= self.document <= MAXIMUM):
            raise AppError("ocr_token_settings_invalid", "OCR output settings are invalid", status_code=422)

    @property
    def content_hash(self):
        body = {REQUEST_KEY: self.request, DOCUMENT_KEY: self.document,
                "ocr_token_budget_basis": "output", "ocr_token_budget_policy": NATIVE_POLICY}
        return sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def snapshot(self):
        return {REQUEST_KEY: self.request, DOCUMENT_KEY: self.document,
                "ocr_token_budget_basis": "output", "ocr_token_budget_policy": NATIVE_POLICY,
                "ocr_token_settings_hash": self.content_hash}

    def request_limit(self, remaining):
        """Smaller of the request setting and the remaining document budget; ocr_native also caps it at the
        model's max_output_tokens (REL426-020)."""
        if type(remaining) is not int or remaining <= 0:
            raise AppError("ocr_document_output_budget_exhausted", "OCR document output budget is exhausted", status_code=422)
        return min(self.request, remaining)


def native_from_snapshot(snapshot):
    """Unlike from_snapshot there is no legacy case: a native OCR snapshot without the v2 keys is invalid."""
    if (not all(key in snapshot for key in NATIVE_SNAPSHOT_KEYS)
            or snapshot["ocr_token_budget_basis"] != "output"
            or snapshot["ocr_token_budget_policy"] != NATIVE_POLICY):
        raise AppError("ocr_token_settings_invalid", "OCR output snapshot is invalid", status_code=409)
    values = NativeOCRTokenSettings(snapshot[REQUEST_KEY], snapshot[DOCUMENT_KEY])
    if snapshot["ocr_token_settings_hash"] != values.content_hash:
        raise AppError("ocr_token_settings_invalid", "OCR output snapshot is invalid", status_code=409)
    return values


def native_from_rows(rows, *, defaults=False):
    by_key = {row.key: row for row in rows if row.key in NATIVE_KEYS}
    if set(by_key) != set(NATIVE_KEYS):
        raise AppError("ocr_token_settings_missing", "OCR output settings must be initialized", status_code=503)
    if any(row.value_type != "integer" or row.unit != "output_tokens" for row in by_key.values()):
        raise AppError("ocr_token_settings_invalid", "OCR output setting metadata is invalid", status_code=503)
    field = "default_value" if defaults else "value"
    return NativeOCRTokenSettings(getattr(by_key[REQUEST_KEY], field), getattr(by_key[DOCUMENT_KEY], field))


def legacy_page_from_rows(rows, *, defaults=False):
    """Value of the retired per-page setting; the system settings route still shows it but refuses changes."""
    row = next((row for row in rows if row.key == PAGE_KEY), None)
    value = getattr(row, "default_value" if defaults else "value", None)
    if (row is None or row.value_type != "integer" or row.unit != "output_tokens"
            or type(value) is not int or not 1 <= value <= MAXIMUM):
        raise AppError("ocr_token_settings_invalid", "Legacy OCR output setting metadata is invalid", status_code=503)
    return value


def load_native_settings(session):
    rows = list(session.scalars(select(SystemParameter).where(SystemParameter.key.in_(NATIVE_KEYS))
        .order_by(SystemParameter.key).execution_options(populate_existing=True)))
    return native_from_rows(rows)
