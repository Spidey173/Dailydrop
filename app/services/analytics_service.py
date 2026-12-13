"""Admin Analytics Service."""

from __future__ import annotations

from typing import Any, Dict

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.analytics_repo import AnalyticsRepository


class AnalyticsService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = AnalyticsRepository(session)

    async def get_full_analytics(self, *, low_stock_threshold: int = 10) -> Dict[str, Any]:
        overview = await self.repo.get_overview_metrics(low_stock_threshold=low_stock_threshold)
        inventory_health = await self.repo.get_inventory_health(
            low_stock_threshold=low_stock_threshold
        )
        top_products = await self.repo.get_top_products(limit=10)
        category_breakdown = await self.repo.get_category_breakdown()
        top_customers = await self.repo.get_top_customers(limit=10)
        return {
            "success": True,
            "overview": overview,
            "inventory_health": inventory_health,
            "top_products": top_products,
            "category_breakdown": category_breakdown,
            "top_customers": top_customers,
        }
