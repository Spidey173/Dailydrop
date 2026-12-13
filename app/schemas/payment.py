"""Payment verification and Razorpay webhook Pydantic v2 schemas."""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field


class VerifyPaymentRequest(BaseModel):
    razorpay_order_id: str = Field(..., min_length=3, max_length=100)
    razorpay_payment_id: str = Field(..., min_length=3, max_length=100)
    razorpay_signature: str = Field(..., min_length=1, max_length=256)


class VerifyPaymentResponse(BaseModel):
    success: bool = True
    message: str
    order_id: int
    payment_id: str
    total_amount: Decimal
    status: str
    idempotent_replay: bool = False


class WebhookAckResponse(BaseModel):
    status: str = Field(..., examples=["ok", "ignored", "already_processed"])
    event: Optional[str] = None
    order_id: Optional[int] = None
    message: Optional[str] = None
