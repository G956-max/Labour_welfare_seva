"""Schemas for health and readiness probe endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class HealthData(BaseModel):
    status: Literal["ok"]
    service: str
    environment: str
    version: str


class ReadinessChecks(BaseModel):
    database: Literal["ok", "unavailable"]


class ReadinessData(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: ReadinessChecks
