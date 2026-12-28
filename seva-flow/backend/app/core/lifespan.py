"""Application lifespan: validated startup initialization and graceful shutdown."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import inspect

from app.core.config import Settings
from app.core.database import configure_database
from app.services.compat_service import ensure_standard_admin

logger = logging.getLogger(__name__)


def build_lifespan(settings: Settings):
    """Build a FastAPI lifespan context manager bound to the given validated settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db_manager = configure_database(settings)
        app.state.settings = settings
        app.state.db_manager = db_manager

        db_ok, latency_ms = db_manager.check_connection()
        if db_ok:
            logger.info(
                "Startup database connectivity verified",
                extra={"latency_ms": latency_ms},
            )
            if settings.admin_password and "users" in inspect(db_manager.engine).get_table_names():
                with db_manager.session_factory() as session:
                    ensure_standard_admin(session, settings)
                logger.info("Standard admin account verified")
        else:
            # Do not crash startup so /api/v1/health stays live while /api/v1/ready reports 503.
            logger.warning(
                "Startup database connectivity check failed; readiness will report unavailable",
                extra={"latency_ms": latency_ms},
            )

        logger.info(
            "SevaFlow backend started",
            extra={
                "app_name": settings.app_name,
                "version": settings.app_version,
                "openapi_enabled": bool(settings.openapi_enabled),
            },
        )
        try:
            yield
        finally:
            db_manager.dispose()
            logger.info("SevaFlow backend shutdown complete")

    return lifespan
