"""Service layer encapsulating health and readiness probe logic."""

from __future__ import annotations

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.schemas.health import HealthData, ReadinessChecks, ReadinessData


def get_health_status(settings: Settings) -> HealthData:
    """Return non-sensitive application liveness information."""
    return HealthData(
        status="ok",
        service=settings.app_name,
        environment=settings.app_env,
        version=settings.app_version,
    )


def get_readiness_status(db_manager: DatabaseManager) -> tuple[bool, ReadinessData]:
    """Check runtime dependencies required to serve traffic."""
    db_ok, _latency_ms = db_manager.check_connection()
    data = ReadinessData(
        status="ready" if db_ok else "not_ready",
        checks=ReadinessChecks(database="ok" if db_ok else "unavailable"),
    )
    return db_ok, data
