from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from anyio.to_thread import current_default_thread_limiter
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.router import api_router, public_api_router
from app.core.config import Settings, get_settings
from app.core.errors import AppError, app_error_handler, http_error_handler, validation_error_handler
from app.core.logging import configure_logging
from app.core.middleware import RequestIdMiddleware


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    # CHG-606 APITHREADS606-001: synchronous routes and `run_blocking` share this process-wide thread limit.
    current_default_thread_limiter().total_tokens = application.state.settings.api_threads
    yield


def create_app(settings: Settings | None = None) -> FastAPI:
    effective_settings = settings or get_settings()
    configure_logging(effective_settings.log_level, effective_settings.log_format)
    application = FastAPI(title="NomoSmart API", version="0.6.6", lifespan=_lifespan)
    application.state.settings = effective_settings
    application.add_middleware(RequestIdMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=effective_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-Id", "X-NomoSmart-API-Key", "X-CSRF-Token"],
        expose_headers=["X-Total-Count", "X-Next-Cursor"],
    )
    application.add_exception_handler(AppError, app_error_handler)
    application.add_exception_handler(RequestValidationError, validation_error_handler)
    application.add_exception_handler(StarletteHTTPException, http_error_handler)
    # CHG-575 PERF575-006: queued background work starts right after its request commits.
    from app.services import outbox_wakeup
    outbox_wakeup.install()
    # CHG-577 RPTCACHE577-001: report summary figures are cached briefly; committed writes clear them.
    from app.domain import report_summary_cache
    report_summary_cache.install()
    application.include_router(api_router)
    application.include_router(public_api_router)

    @application.get("/")
    def welcome() -> dict[str, str]:
        return {"message": "NomoSmart API", "version": "v1"}

    return application


app = create_app()
