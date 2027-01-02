from __future__ import annotations

import logging
import re
import time
from contextvars import ContextVar
from uuid import uuid4

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.dependency_log import REQUEST_ID
from app.core.errors import unhandled_error_response


logger = logging.getLogger("nomosmart.request")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
# CHG-511 REEMB511-004: lets project access tell a write (or search) request from a read without each route saying so.
REQUEST_METHOD: ContextVar[str | None] = ContextVar("request_method", default=None)
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def request_id_from(value: str | None) -> str:
    # Client-supplied IDs reach logs and audit rows; accept only bounded tokens.
    return value if value and REQUEST_ID_PATTERN.fullmatch(value) else str(uuid4())


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = request_id_from(request.headers.get("X-Request-Id"))
        request.state.request_id = request_id
        REQUEST_METHOD.set(request.method.upper())
        REQUEST_ID.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.exception(
                "request_failed",
                extra={"request_id": request_id, "method": request.method, "path": request.url.path, "status_code": 500, "latency_ms": latency_ms, "result": "error", "error_code": "unhandled_exception"},
            )
            return unhandled_error_response(request)
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Request-Id"] = request_id
        extra = {"request_id": request_id, "method": request.method, "path": request.url.path, "status_code": response.status_code, "latency_ms": latency_ms, "result": "success" if response.status_code < 400 else "error"}
        # CHG-440 PUBIDEM440-005/007: error code and Idempotency-Key outcome set by handlers and routes.
        for key in ("error_code", "idempotency"):
            value = getattr(request.state, key, None)
            if value is not None and (key != "error_code" or response.status_code >= 400):
                extra[key] = value
        logger.info("request_completed", extra=extra)
        return response
