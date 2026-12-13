"""
Cash-on-Delivery Checkout Service.

Preserves all DailyDrop transactional & concurrency guarantees:
- Authoritative Decimal catalog pricing.
- Atomic PostgreSQL inventory reservation (sorted product_id order to avoid deadlocks).
- Idempotency with cross-user isolation (409 on cross-user replay).
"""

from __future__ import annotations

import logging
import random
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.order_repo import OrderRepository
from app.services.idempotency_service import IdempotencyService
from app.services.inventory_service import InventoryService
from app.services.pricing_service import PricingService

logger = logging.getLogger(__name__)


class CheckoutService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.pricing_service = PricingService(session)
        self.inventory_service = InventoryService(session)
        self.order_repo = OrderRepository(session)

    async def place_cod_order(
        self,
        *,
        user_id: int,
        full_name: str,
        phone_number: str,
        address: str,
        city: str,
        raw_items: List[Dict[str, Any]],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Place a Cash-on-Delivery order atomically with idempotency and stock locking."""
        cached, acquired = await IdempotencyService.check_and_lock(
            key=idempotency_key, user_id=user_id
        )
        if cached is not None:
            replay = dict(cached)
            replay["idempotent_replay"] = True
            return replay

        try:
            priced = await self.pricing_service.evaluate_items(raw_items, include_delivery_fee=True)
            await self.inventory_service.reserve_stock(priced.items)

            duration = random.randint(10, 20)
            order = await self.order_repo.create_order_with_items(
                user_id=user_id,
                full_name=full_name,
                phone_number=phone_number,
                address=address,
                products_ordered=priced.summary_text,
                total_amount=priced.total_amount,
                status="Processing",
                payment_method="Cash on Delivery",
                payment_id=None,
                city=city or "Unknown",
                delivery_duration_minutes=duration,
                items=[item.to_dict() for item in priced.items],
            )

            response_payload = {
                "success": True,
                "message": "Order placed successfully!",
                "order_id": order.order_id,
                "total_amount": str(order.total_amount),
                "status": order.status,
                "payment_method": order.payment_method,
                "idempotent_replay": False,
            }
            if acquired:
                await IdempotencyService.save_response(
                    key=idempotency_key,
                    user_id=user_id,
                    response_payload=response_payload,
                    session=self.session,
                )

            await self.session.commit()
            return response_payload
        except Exception:
            await self.session.rollback()
            if acquired:
                await IdempotencyService.release_lock(key=idempotency_key)
            raise
