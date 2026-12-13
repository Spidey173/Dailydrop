"""Cart validation and pricing evaluation Pydantic v2 schemas."""

from __future__ import annotations

from decimal import Decimal
from typing import List

from pydantic import BaseModel, Field


class CartItemInput(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0, le=100)


class CartValidateRequest(BaseModel):
    items: List[CartItemInput] = Field(..., min_length=1, max_length=100)


class CartItemEvaluated(BaseModel):
    product_id: int
    name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal
    available_stock: int
    in_stock: bool
    image_path: str | None = None


class CartValidateResponse(BaseModel):
    success: bool = True
    items: List[CartItemEvaluated]
    subtotal: Decimal
    delivery_fee: Decimal
    total_amount: Decimal
    all_in_stock: bool
