"""Admin analytics, outbox, and traffic telemetry Pydantic v2 schemas."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict


class OverviewMetricsResponse(BaseModel):
    total_revenue: Decimal
    total_orders: int
    total_customers: int
    total_products: int
    low_stock_count: int
    pending_outbox_count: int
    dead_letter_outbox_count: int


class InventoryHealthItem(BaseModel):
    product_id: int
    name: str
    category: str
    stock: int
    price: Decimal
    status: str


class TopProductItem(BaseModel):
    product_id: Optional[int] = None
    product_name: str
    units_sold: int
    revenue: Decimal


class CategoryBreakdownItem(BaseModel):
    category: str
    product_count: int
    total_stock: int
    revenue: Decimal


class CustomerAnalyticsItem(BaseModel):
    user_id: int
    name: str
    email: str
    order_count: int
    total_spent: Decimal


class AnalyticsResponse(BaseModel):
    success: bool = True
    overview: OverviewMetricsResponse
    inventory_health: List[InventoryHealthItem]
    top_products: List[TopProductItem]
    category_breakdown: List[CategoryBreakdownItem]
    top_customers: List[CustomerAnalyticsItem]


class OutboxEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: str
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: Any
    status: str
    retry_count: int
    error_message: Optional[str] = None
    created_at: Optional[datetime] = None
    processed_at: Optional[datetime] = None


class TrafficPulseResponse(BaseModel):
    success: bool = True
    active_requests_1m: int
    timestamp: str
