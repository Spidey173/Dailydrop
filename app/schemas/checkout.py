"""Checkout request and response Pydantic v2 schemas."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class CheckoutItemInput(BaseModel):
    id: Optional[int] = Field(default=None, gt=0)
    product_id: Optional[int] = Field(default=None, gt=0)
    name: Optional[str] = Field(default=None, max_length=150)
    quantity: int = Field(..., gt=0, le=100)

    @property
    def resolved_product_id(self) -> Optional[int]:
        return self.product_id or self.id


class CheckoutBaseRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=100)
    phone_number: str = Field(..., min_length=7, max_length=20)
    address: str = Field(..., min_length=5, max_length=500)
    city: str = Field(default="Unknown", max_length=100)
    products: List[CheckoutItemInput] = Field(..., min_length=1, max_length=100)

    @field_validator("full_name", "address", "city")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip()

    @field_validator("phone_number")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        cleaned = re.sub(r"[\s\-()]", "", v.strip())
        if not re.match(r"^\+?\d{7,15}$", cleaned):
            raise ValueError("Phone number must contain 7 to 15 digits.")
        return cleaned


class CODCheckoutRequest(CheckoutBaseRequest):
    pass


class CreateRazorpayOrderRequest(CheckoutBaseRequest):
    pass


class CreateRazorpayOrderResponse(BaseModel):
    success: bool = True
    razorpay_order_id: str
    order_id: str
    amount_paise: int
    amount: int
    amount_rupees: Decimal
    currency: str = "INR"
    key_id: str
    demo_mode: bool = False
