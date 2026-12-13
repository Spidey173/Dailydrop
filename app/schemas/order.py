"""Order and order-item Pydantic v2 schemas."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import PaginationMeta

OrderStatusLiteral = Literal[
    "Paid",
    "Processing",
    "Packed",
    "Shipped",
    "Out for Delivery",
    "Delivered",
    "Cancelled",
]


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    product_id: Optional[int] = None
    product_name: str
    price: Decimal
    quantity: int
    subtotal: Decimal
    image_path: Optional[str] = None


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: int
    user_id: Optional[int] = None
    full_name: str
    phone_number: str
    address: str
    products_ordered: str
    total_amount: Decimal
    status: str
    payment_method: str
    payment_id: Optional[str] = None
    order_date: Optional[datetime] = None
    city: Optional[str] = None
    delivery_duration_minutes: Optional[Decimal] = None
    items: List[OrderItemResponse] = Field(default_factory=list)


class OrderListResponse(BaseModel):
    success: bool = True
    orders: List[OrderResponse]
    pagination: Optional[PaginationMeta] = None


class OrderStatusResponse(BaseModel):
    success: bool = True
    order_id: int
    status: str
    delivery_duration_minutes: int
    elapsed_minutes: float
    remaining_minutes: int
    progress_percent: int
    payment_method: str


class OrderStatusUpdateRequest(BaseModel):
    status: OrderStatusLiteral


class OrderCreateResponse(BaseModel):
    success: bool = True
    message: str
    order_id: int
    total_amount: Decimal
    status: str
    payment_method: str
    idempotent_replay: bool = False
