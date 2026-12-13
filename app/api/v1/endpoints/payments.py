"""Razorpay online payment order creation and verification endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import rate_limit
from app.models.user import User
from app.schemas.checkout import CreateRazorpayOrderRequest, CreateRazorpayOrderResponse
from app.schemas.payment import VerifyPaymentRequest, VerifyPaymentResponse
from app.services.checkout_service import CheckoutService

router = APIRouter(prefix="/payments", tags=["Payments"])


@router.post(
    "/create-order",
    response_model=CreateRazorpayOrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a Razorpay payment order and save pending checkout details",
    dependencies=[Depends(rate_limit(15, 60, "payment_create"))],
)
async def create_payment_order(
    payload: CreateRazorpayOrderRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CreateRazorpayOrderResponse:
    service = CheckoutService(db)
    result = await service.create_razorpay_order(
        user_id=current_user.id,
        full_name=payload.full_name,
        phone_number=payload.phone_number,
        address=payload.address,
        city=payload.city,
        raw_items=[item.model_dump() for item in payload.products],
        idempotency_key=idempotency_key,
    )
    return CreateRazorpayOrderResponse(**result)


@router.post(
    "/verify",
    response_model=VerifyPaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify Razorpay payment signature and atomically finalize the order",
    dependencies=[Depends(rate_limit(20, 60, "payment_verify"))],
)
async def verify_payment(
    payload: VerifyPaymentRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> VerifyPaymentResponse:
    service = CheckoutService(db)
    result = await service.verify_razorpay_payment(
        user_id=current_user.id,
        razorpay_order_id=payload.razorpay_order_id,
        razorpay_payment_id=payload.razorpay_payment_id,
        razorpay_signature=payload.razorpay_signature,
    )
    return VerifyPaymentResponse(**result)
