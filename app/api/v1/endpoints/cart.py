"""Cart validation and authoritative pricing endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.schemas.cart import CartItemEvaluated, CartValidateRequest, CartValidateResponse
from app.services.pricing_service import PricingService

router = APIRouter(prefix="/cart", tags=["Cart"])


@router.post(
    "/validate",
    response_model=CartValidateResponse,
    status_code=status.HTTP_200_OK,
    summary="Validate cart items against live catalog pricing and stock",
)
async def validate_cart(
    payload: CartValidateRequest,
    db: AsyncSession = Depends(get_db),
) -> CartValidateResponse:
    service = PricingService(db)
    priced = await service.evaluate_items(
        [item.model_dump() for item in payload.items],
        include_delivery_fee=True,
    )
    return CartValidateResponse(
        success=True,
        items=[
            CartItemEvaluated(
                product_id=item.product_id,
                name=item.product_name,
                unit_price=item.unit_price,
                quantity=item.quantity,
                line_total=item.line_total,
                available_stock=item.available_stock,
                in_stock=item.available_stock >= item.quantity,
                image_path=item.image_path,
            )
            for item in priced.items
        ],
        subtotal=priced.subtotal,
        delivery_fee=priced.delivery_fee,
        total_amount=priced.total_amount,
        all_in_stock=priced.all_in_stock,
    )
