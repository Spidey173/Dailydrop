"""Admin Analytics & Telemetry Service."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict

from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.redis import redis_manager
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

    @staticmethod
    async def get_traffic_pulse() -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        bucket = f"traffic:pulse:{now.strftime('%Y%m%d%H%M')}"
        count = 0
        if redis_manager.client is not None:
            try:
                raw = await redis_manager.client.get(bucket)
                count = int(raw) if raw is not None else 0
            except Exception:
                count = 0
        return {
            "success": True,
            "active_requests_1m": count,
            "timestamp": now.isoformat(),
        }
