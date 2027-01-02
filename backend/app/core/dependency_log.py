"""One `dependency_failed` warning per failed operation with the software NomoSmart connects to (CHG-642 DEPLOG642-001..003).

The shared clients call this where an operation fails, so the log names the software and the reason while the page shows a
short text. Only codes and types are logged, never the other side's message: it can quote keys, queries or document text.
Nothing here ever raises; a failure that cannot be described leaves fields out.
"""
from __future__ import annotations

import errno
import logging
import re
import sys
from contextvars import ContextVar

logger = logging.getLogger("nomosmart.dependency")

POSTGRESQL, REDIS, S3, OPENSEARCH, NEO4J = "postgresql", "redis", "s3", "opensearch", "neo4j"
LDAP, OIDC, AI_MODEL, EXTERNAL_SOURCE = "ldap", "oidc", "ai_model", "external_source"

# Set by the request middleware; empty in background work, which is named by its task instead.
REQUEST_ID: ContextVar[str | None] = ContextVar("dependency_request_id", default=None)

# Storage answers that are part of normal work: nothing there, already there, or changed meanwhile.
NORMAL_ANSWERS = frozenset({404, 409, 412})
_SAFE = re.compile(r"[A-Za-z0-9_.:\-]{1,120}")
_CAUSES = 8

_TIMEOUT = re.compile(r"Timeout|TimedOut|DeadlineExceeded", re.IGNORECASE)
_AUTHENTICATION = re.compile(r"^(AuthError|TokenExpired|Forbidden|AuthenticationError|AuthenticationWrongNumberOfArgsError|NoPermissionError)$"
                             r"|^Neo\.ClientError\.Security\.|^28[0-9A-Z]{3}$|^invalid_client$|^unauthorized_client$")
_UNREACHABLE = re.compile(r"^(ServiceUnavailable|SessionExpired|ConnectError|ReadError|WriteError|CloseError|RemoteProtocolError|ProxyError"
                          r"|ConnectionError|BusyLoadingError|MasterNotFoundError|LDAPSocket\w*|LDAPSessionTerminated\w*|IncompleteRead)$"
                          r"|^08[0-9A-Z]{3}$|^57P0[123]$")


def report_failure(dependency: str, operation: str, error: BaseException | None = None, *, status: int | None = None,
                   code: object = None, category: str | None = None) -> None:
    """Log one failed operation. `status` and `code` are what the software itself reported."""
    try:
        errors = _chain(error)
        code = code if code is not None else _upstream_code(errors)
        fields = {
            "dependency": dependency,
            "category": category or _category(errors, status, code),
            "operation": _safe(operation),
            "exception_type": type(errors[0]).__name__ if errors else None,
            "cause_type": type(errors[-1]).__name__ if len(errors) > 1 else None,
            "upstream_status": status,
            "upstream_code": _safe(code),
            "request_id": REQUEST_ID.get(),
            "worker_task": _worker_task(),
        }
        logger.warning("dependency_failed", extra={key: value for key, value in fields.items() if value is not None})
    except Exception:  # noqa: BLE001, S110 - describing a failure must never change the operation that failed
        pass


def report_status(dependency: str, operation: str, status: int, *, code: object = None, normal: frozenset[int] = NORMAL_ANSWERS) -> None:
    """Log an answer with an error status, except the ones that belong to normal work."""
    if status >= 300 and status not in normal:
        report_failure(dependency, operation, status=status, code=code)


def _chain(error: BaseException | None) -> list[BaseException]:
    """The error and what caused it, outermost first."""
    errors: list[BaseException] = []
    while error is not None and error not in errors and len(errors) < _CAUSES:
        errors.append(error)
        error = error.__cause__ or getattr(error, "orig", None) or (None if error.__suppress_context__ else error.__context__)
    return errors


def _upstream_code(errors: list[BaseException]) -> str | None:
    for error in errors:
        for name in ("code", "pgcode"):
            value = getattr(error, name, None)
            if isinstance(value, str) and value:
                return value
    for error in errors:
        if isinstance(error, OSError) and error.errno in errno.errorcode:
            return errno.errorcode[error.errno]
    return None


def _category(errors: list[BaseException], status: int | None, code: object) -> str:
    names = [name for error in errors for name in (kind.__name__ for kind in type(error).__mro__)]
    if isinstance(code, str):
        names.append(code)
    if status in {401, 403} or any(_AUTHENTICATION.search(name) for name in names):
        return "authentication"
    if status in {408, 504} or any(_TIMEOUT.search(name) for name in names) or code == "57014":
        return "timeout"
    if status is not None:
        return "rejected"
    if any(_UNREACHABLE.search(name) for name in names) or any(isinstance(error, OSError) for error in errors):
        return "unreachable"
    return "rejected" if code is not None else "other"


def _safe(value: object) -> str | None:
    text = str(value) if value is not None else ""
    return text if _SAFE.fullmatch(text) else None


def _worker_task() -> str | None:
    celery = sys.modules.get("celery")
    task = celery.current_task if celery is not None else None
    return task.name if task else None
