from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    request_id: str


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


def error_code(exc: BaseException, default: str) -> str:
    """The business error code of an exception: an AppError's code, otherwise the caller's default.

    CHG-520 ERR520-001: other exceptions may carry an unrelated `.code` (SQLAlchemy "gkpj", an HTTP status),
    which must never be stored or shown as a NomoSmart error code.
    """
    return exc.code if isinstance(exc, AppError) else default


def unhandled_error_response(request: Request) -> JSONResponse:
    """A pre-response failure must never expose a server exception or SQL."""
    request_id = getattr(request.state, "request_id", "unknown")
    payload = ErrorBody(code="unhandled_exception", message="Request failed", request_id=request_id)
    return JSONResponse(status_code=500, content=payload.model_dump(), headers={"X-Request-Id": request_id})


def _remember_error_code(request: Request, code: str) -> None:
    """CHG-440 PUBIDEM440-005: the request log reports which error a failed request returned."""
    request.state.error_code = code


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    _remember_error_code(request, exc.code)
    if _open_responses_request(request):
        from app.domain.responses_service import error_payload

        return JSONResponse(status_code=exc.status_code, content=error_payload(exc, request_id))
    payload = ErrorBody(
        code=exc.code,
        message=exc.message,
        details=exc.details,
        request_id=request_id,
    )
    headers = {"Retry-After": "5"} if exc.code == "upload_capacity_exhausted" else None
    return JSONResponse(status_code=exc.status_code, content=payload.model_dump(), headers=headers)


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    _remember_error_code(request, "invalid_request_body" if _open_responses_request(request) else "validation_error")
    if _open_responses_request(request):
        # CHG-434 D434-02: Open Responses reports malformed requests as 400 invalid_request.
        from app.domain.responses_service import error_payload

        location = [str(part) for part in (exc.errors()[0]["loc"] if exc.errors() else []) if part != "body"]
        error = AppError("invalid_request_body", "Request body is not valid JSON for this endpoint", details={"param": ".".join(location) or None})
        return JSONResponse(status_code=400, content=error_payload(error, request_id))
    details = {"errors": [{"location": list(error["loc"]), "type": error["type"]} for error in exc.errors()]}
    payload = ErrorBody(code="validation_error", message="Request validation failed", details=details, request_id=request_id)
    return JSONResponse(status_code=422, content=payload.model_dump())


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    code = "not_found" if exc.status_code == 404 else "http_error"
    _remember_error_code(request, code)
    payload = ErrorBody(code=code, message="Resource was not found" if exc.status_code == 404 else "Request failed", request_id=request_id)
    return JSONResponse(status_code=exc.status_code, content=payload.model_dump())


def _open_responses_request(request: Request) -> bool:
    """CHG-434 ORESP434-006: the Open Responses entry points use its error envelope."""
    from app.domain.responses_service import is_open_responses_path

    return is_open_responses_path(request.url.path)
