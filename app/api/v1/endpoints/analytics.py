"""Inventory, revenue, and customer analytics endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies.auth import require_admin
from app.models.user import User
from app.schemas.admin import AnalyticsResponse
from app.services.analytics_service import AnalyticsService

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get(
    "",
    response_model=AnalyticsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get comprehensive inventory, revenue, and customer analytics",
)
async def get_analytics(
    low_stock_threshold: int = Query(default=10, ge=0, le=1000),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AnalyticsResponse:
    service = AnalyticsService(db)
    data = await service.get_full_analytics(low_stock_threshold=low_stock_threshold)
    return AnalyticsResponse(**data)
