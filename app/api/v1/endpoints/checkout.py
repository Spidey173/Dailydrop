"""Checkout endpoints (Cash on Delivery with Idempotency-Key support)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import rate_limit
from app.models.user import User
from app.schemas.checkout import CODCheckoutRequest
from app.schemas.order import OrderCreateResponse
from app.services.checkout_service import CheckoutService

router = APIRouter(prefix="/checkout", tags=["Checkout"])


@router.post(
    "/cod",
    response_model=OrderCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Place a Cash on Delivery order atomically",
    dependencies=[Depends(rate_limit(15, 60, "checkout_cod"))],
)
async def place_cod_order(
    payload: CODCheckoutRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrderCreateResponse:
    service = CheckoutService(db)
    result = await service.place_cod_order(
        user_id=current_user.id,
        full_name=payload.full_name,
        phone_number=payload.phone_number,
        address=payload.address,
        city=payload.city,
        raw_items=[item.model_dump() for item in payload.products],
        idempotency_key=idempotency_key,
    )
    return OrderCreateResponse(**result)
