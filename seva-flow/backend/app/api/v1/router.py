"""Version 1 API router aggregation."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints.admin_centres import router as admin_centres_router
from app.api.v1.endpoints.applications import router as applications_router
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.centres import router as centres_router
from app.api.v1.endpoints.documents import router as documents_router
from app.api.v1.endpoints.finance import router as finance_router
from app.api.v1.endpoints.health import router as health_router

api_v1_router = APIRouter()
api_v1_router.include_router(health_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(centres_router)
api_v1_router.include_router(admin_centres_router)
api_v1_router.include_router(applications_router)
api_v1_router.include_router(documents_router)
api_v1_router.include_router(finance_router)
