from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.readiness_diagnostics import ReadinessDiagnostics
from app.deployment.bootstrap import runtime_bootstrap_status
from app.integrations.health import check_dependencies


router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy"}


@router.get("/ready", response_model=None)
def readiness(request: Request) -> dict[str, object] | JSONResponse:
    return _readiness(request, include_worker=True)


@router.get("/ready/serving", response_model=None)
def serving_readiness(request: Request) -> dict[str, object] | JSONResponse:
    """READY544-001: the Kubernetes readiness probe; a stuck Worker does not take the API out of service."""
    return _readiness(request, include_worker=False)


def _readiness(request: Request, *, include_worker: bool) -> dict[str, object] | JSONResponse:
    settings = request.app.state.settings
    recorder = ReadinessDiagnostics()
    result = "error"
    try:
        statuses = [*check_dependencies(settings, recorder=recorder, include_worker=include_worker), *runtime_bootstrap_status(settings, recorder=recorder)]
        dependencies = {status.name: {"healthy": status.healthy, "detail": status.detail} for status in statuses}
        payload = {"status": "ready" if all(status.healthy for status in statuses) else "not_ready", "dependencies": dependencies}
        result = "healthy" if payload["status"] == "ready" else "unhealthy"
        if payload["status"] != "ready":
            return JSONResponse(status_code=503, content=payload)
        return payload
    finally:
        recorder.emit(getattr(request.state, "request_id", None), result)
