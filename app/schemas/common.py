"""Common Pydantic v2 schemas: error envelopes, pagination, health, and messages."""

from __future__ import annotations

from typing import Dict, Generic, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class ErrorDetail(BaseModel):
    code: str = Field(..., examples=["RESOURCE_NOT_FOUND"])
    message: str = Field(..., examples=["The requested resource was not found."])
    request_id: str = Field(..., examples=["9f1c2e8a4b5d6e7f"])


class ErrorResponse(BaseModel):
    error: ErrorDetail


class MessageResponse(BaseModel):
    success: bool = True
    message: str


class PaginationMeta(BaseModel):
    page: int = Field(..., ge=1)
    per_page: int = Field(..., ge=1)
    total: int = Field(..., ge=0)
    total_pages: int = Field(..., ge=0)
    has_next: bool
    has_prev: bool


class PaginatedResponse(BaseModel, Generic[T]):
    model_config = ConfigDict(from_attributes=True)

    items: List[T]
    pagination: PaginationMeta


class HealthLiveResponse(BaseModel):
    status: str = Field(..., examples=["alive"])
    service: str
    version: str


class HealthReadyResponse(BaseModel):
    status: str = Field(..., examples=["ready"])
    service: str
    version: str
    checks: Dict[str, str]
    degraded_reasons: Optional[List[str]] = None
