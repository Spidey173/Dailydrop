"""Async SQLAlchemy 2.0 repository for Inventory, Revenue, and Customer Analytics.

Never swallows database exceptions into empty lists.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order, OrderItem
from app.models.outbox import OutboxEvent
from app.models.product import Product
from app.models.user import User


class AnalyticsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_overview_metrics(self, low_stock_threshold: int = 10) -> Dict[str, Any]:
        revenue_res = await self.session.execute(
            select(func.coalesce(func.sum(Order.total_amount), 0)).where(
                Order.status != "Cancelled"
            )
        )
        total_revenue = Decimal(str(revenue_res.scalar_one() or 0)).quantize(Decimal("0.01"))

        total_orders = int(
            (await self.session.execute(select(func.count(Order.order_id)))).scalar_one() or 0
        )
        total_customers = int(
            (
                await self.session.execute(
                    select(func.count(User.id)).where(User.role == "customer")
                )
            ).scalar_one()
            or 0
        )
        total_products = int(
            (await self.session.execute(select(func.count(Product.product_id)))).scalar_one() or 0
        )
        low_stock_count = int(
            (
                await self.session.execute(
                    select(func.count(Product.product_id)).where(
                        Product.stock <= low_stock_threshold
                    )
                )
            ).scalar_one()
            or 0
        )
        pending_outbox_count = int(
            (
                await self.session.execute(
                    select(func.count(OutboxEvent.id)).where(
                        OutboxEvent.status.in_(["PENDING", "FAILED"])
                    )
                )
            ).scalar_one()
            or 0
        )
        dead_letter_outbox_count = int(
            (
                await self.session.execute(
                    select(func.count(OutboxEvent.id)).where(OutboxEvent.status == "DEAD_LETTER")
                )
            ).scalar_one()
            or 0
        )

        return {
            "total_revenue": total_revenue,
            "total_orders": total_orders,
            "total_customers": total_customers,
            "total_products": total_products,
            "low_stock_count": low_stock_count,
            "pending_outbox_count": pending_outbox_count,
            "dead_letter_outbox_count": dead_letter_outbox_count,
        }

    async def get_inventory_health(self, low_stock_threshold: int = 10) -> List[Dict[str, Any]]:
        result = await self.session.execute(
            select(Product).order_by(Product.stock.asc(), Product.product_id.asc())
        )
        items: List[Dict[str, Any]] = []
        for p in result.scalars().all():
            if p.stock == 0:
                status = "OUT_OF_STOCK"
            elif p.stock <= low_stock_threshold:
                status = "LOW_STOCK"
            else:
                status = "HEALTHY"
            items.append(
                {
                    "product_id": p.product_id,
                    "name": p.name,
                    "category": p.category,
                    "stock": int(p.stock),
                    "price": Decimal(str(p.price)).quantize(Decimal("0.01")),
                    "status": status,
                }
            )
        return items

    async def get_top_products(self, limit: int = 10) -> List[Dict[str, Any]]:
        stmt = (
            select(
                OrderItem.product_id,
                OrderItem.product_name,
                func.sum(OrderItem.quantity).label("units_sold"),
                func.sum(OrderItem.price * OrderItem.quantity).label("revenue"),
            )
            .join(Order, Order.order_id == OrderItem.order_id)
            .where(Order.status != "Cancelled")
            .group_by(OrderItem.product_id, OrderItem.product_name)
            .order_by(desc("revenue"))
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [
            {
                "product_id": row.product_id,
                "product_name": row.product_name,
                "units_sold": int(row.units_sold or 0),
                "revenue": Decimal(str(row.revenue or 0)).quantize(Decimal("0.01")),
            }
            for row in result.fetchall()
        ]

    async def get_category_breakdown(self) -> List[Dict[str, Any]]:
        prod_stmt = (
            select(
                Product.category,
                func.count(Product.product_id).label("product_count"),
                func.coalesce(func.sum(Product.stock), 0).label("total_stock"),
            )
            .group_by(Product.category)
            .order_by(Product.category.asc())
        )
        prod_rows = (await self.session.execute(prod_stmt)).fetchall()

        rev_stmt = (
            select(
                Product.category,
                func.coalesce(func.sum(OrderItem.price * OrderItem.quantity), 0).label("revenue"),
            )
            .join(OrderItem, OrderItem.product_id == Product.product_id)
            .join(Order, Order.order_id == OrderItem.order_id)
            .where(Order.status != "Cancelled")
            .group_by(Product.category)
        )
        rev_map = {
            row.category: Decimal(str(row.revenue or 0)).quantize(Decimal("0.01"))
            for row in (await self.session.execute(rev_stmt)).fetchall()
        }

        return [
            {
                "category": row.category,
                "product_count": int(row.product_count or 0),
                "total_stock": int(row.total_stock or 0),
                "revenue": rev_map.get(row.category, Decimal("0.00")),
            }
            for row in prod_rows
        ]

    async def get_top_customers(self, limit: int = 10) -> List[Dict[str, Any]]:
        stmt = (
            select(
                User.id.label("user_id"),
                User.name,
                User.email,
                func.count(Order.order_id).label("order_count"),
                func.coalesce(func.sum(Order.total_amount), 0).label("total_spent"),
            )
            .join(Order, Order.user_id == User.id)
            .where(Order.status != "Cancelled")
            .group_by(User.id, User.name, User.email)
            .order_by(desc("total_spent"))
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [
            {
                "user_id": int(row.user_id),
                "name": row.name,
                "email": row.email,
                "order_count": int(row.order_count or 0),
                "total_spent": Decimal(str(row.total_spent or 0)).quantize(Decimal("0.01")),
            }
            for row in result.fetchall()
        ]
