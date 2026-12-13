"""Async SQLAlchemy 2.0 repository for Orders, OrderItems, and PendingOrders."""

from __future__ import annotations

from decimal import Decimal
import json
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, desc, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.order import Order, OrderItem, PendingOrder


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_order_with_items(
        self,
        *,
        user_id: Optional[int],
        full_name: str,
        phone_number: str,
        address: str,
        products_ordered: str,
        total_amount: Decimal,
        status: str,
        payment_method: str,
        payment_id: Optional[str],
        city: str,
        delivery_duration_minutes: int,
        items: List[Dict[str, Any]],
    ) -> Order:
        order = Order(
            user_id=user_id,
            full_name=full_name,
            phone_number=phone_number,
            address=address,
            products_ordered=products_ordered,
            total_amount=total_amount,
            status=status,
            payment_method=payment_method,
            payment_id=payment_id,
            city=city or "Unknown",
            delivery_duration_minutes=delivery_duration_minutes,
        )
        self.session.add(order)
        await self.session.flush()

        for item in items:
            unit_price = Decimal(str(item.get("unit_price", item.get("price", "0.00"))))
            qty = int(item["quantity"])
            subtotal = Decimal(str(item.get("line_total", unit_price * qty))).quantize(
                Decimal("0.01")
            )
            order_item = OrderItem(
                order_id=order.order_id,
                product_id=item.get("product_id"),
                product_name=str(item["product_name"]),
                price=unit_price,
                quantity=qty,
                image_path=item.get("image_path"),
                subtotal=subtotal,
            )
            self.session.add(order_item)

        await self.session.flush()
        return await self.get_by_id(order.order_id)  # type: ignore[return-value]

    async def get_by_id(self, order_id: int, *, for_update: bool = False) -> Optional[Order]:
        stmt = select(Order).options(selectinload(Order.items)).where(Order.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_payment_id(self, payment_id: str) -> Optional[Order]:
        result = await self.session.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.payment_id == payment_id)
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_by_user(self, user_id: int) -> List[Order]:
        result = await self.session.execute(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.user_id == user_id)
            .order_by(desc(Order.order_date), desc(Order.order_id))
        )
        return list(result.scalars().all())

    async def list_all_paginated(
        self, *, page: int = 1, per_page: int = 50, status: Optional[str] = None
    ) -> Tuple[List[Order], int]:
        stmt = select(Order).options(selectinload(Order.items))
        count_stmt = select(func.count(Order.order_id))
        if status:
            stmt = stmt.where(Order.status == status)
            count_stmt = count_stmt.where(Order.status == status)

        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        offset = (page - 1) * per_page
        result = await self.session.execute(
            stmt.order_by(desc(Order.order_date), desc(Order.order_id))
            .offset(offset)
            .limit(per_page)
        )
        return list(result.scalars().all()), total

    async def update_status(self, order_id: int, new_status: str) -> Optional[Order]:
        order = await self.get_by_id(order_id)
        if order is None:
            return None
        order.status = new_status
        await self.session.flush()
        await self.session.refresh(order)
        return order

    # ------------------------------------------------------------------
    # Pending Orders (Razorpay Pre-Payment Persistence & Recovery)
    # ------------------------------------------------------------------

    async def upsert_pending_order(
        self,
        *,
        razorpay_order_id: str,
        user_id: Optional[int],
        full_name: str,
        phone_number: str,
        address: str,
        products_data: List[Dict[str, Any]],
        total_amount: Decimal,
        city: str = "Unknown",
    ) -> None:
        serialized = json.dumps(products_data, default=str)
        stmt = (
            pg_insert(PendingOrder)
            .values(
                razorpay_order_id=razorpay_order_id,
                user_id=user_id,
                full_name=full_name,
                phone_number=phone_number,
                address=address,
                products_data=serialized,
                total_amount=total_amount,
                city=city or "Unknown",
            )
            .on_conflict_do_update(
                index_elements=["razorpay_order_id"],
                set_={
                    "full_name": full_name,
                    "phone_number": phone_number,
                    "address": address,
                    "products_data": serialized,
                    "total_amount": total_amount,
                    "city": city or "Unknown",
                },
            )
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def get_pending_order(
        self, razorpay_order_id: str, *, for_update: bool = False
    ) -> Optional[PendingOrder]:
        stmt = select(PendingOrder).where(PendingOrder.razorpay_order_id == razorpay_order_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_pending_order(self, razorpay_order_id: str) -> bool:
        result = await self.session.execute(
            delete(PendingOrder).where(PendingOrder.razorpay_order_id == razorpay_order_id)
        )
        await self.session.flush()
        return (int(getattr(result, "rowcount", 0) or 0) or 0) > 0
