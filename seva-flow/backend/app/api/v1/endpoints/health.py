"""Health and readiness probe endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from app.core.database import get_database_manager
from app.core.logging import request_id_ctx
from app.schemas.common import ApiResponse, ErrorDetail, ResponseMeta
from app.schemas.health import HealthData, ReadinessData
from app.services.health_service import get_health_status, get_readiness_status

router = APIRouter(tags=["health"])


def _meta(request: Request) -> ResponseMeta:
    return ResponseMeta(
        request_id=getattr(request.state, "request_id", None) or request_id_ctx.get()
    )


@router.get(
    "/health",
    response_model=ApiResponse[HealthData],
    summary="Application liveness health check",
    description="Returns basic non-sensitive application status without checking external deps.",
)
def health_check(request: Request) -> ApiResponse[HealthData]:
    settings = request.app.state.settings
    return ApiResponse(
        success=True,
        data=get_health_status(settings),
        error=None,
        meta=_meta(request),
    )


@router.get(
    "/ready",
    response_model=ApiResponse[ReadinessData],
    responses={503: {"model": ApiResponse[ReadinessData]}},
    summary="Application readiness check",
    description="Verifies that required runtime dependencies (including PostgreSQL) are reachable.",
)
def readiness_check(request: Request) -> JSONResponse:
    db_manager = getattr(request.app.state, "db_manager", None) or get_database_manager()
    is_ready, readiness = get_readiness_status(db_manager)
    meta = _meta(request)

    if is_ready:
        body = ApiResponse(success=True, data=readiness, error=None, meta=meta)
        return JSONResponse(status_code=status.HTTP_200_OK, content=body.model_dump(mode="json"))

    body = ApiResponse(
        success=False,
        data=readiness,
        error=ErrorDetail(
            code="SERVICE_UNAVAILABLE",
            message="Service is temporarily unavailable.",
            details=[],
        ),
        meta=meta,
    )
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content=body.model_dump(mode="json"),
    )
