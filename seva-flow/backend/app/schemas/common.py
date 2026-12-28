"""Standardized REST API response and error envelopes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class ResponseMeta(BaseModel):
    request_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


class ErrorItem(BaseModel):
    field: str | None = None
    message: str
    type: str | None = None


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list[ErrorItem] = Field(default_factory=list)


class ApiResponse(BaseModel, Generic[T]):
    """Consistent success envelope across all /api/v1 endpoints."""

    success: bool = True
    data: T
    error: ErrorDetail | None = None
    meta: ResponseMeta


class ErrorResponse(BaseModel):
    """Consistent error envelope across all /api/v1 error responses."""

    success: bool = False
    data: Any = None
    error: ErrorDetail
    meta: ResponseMeta
