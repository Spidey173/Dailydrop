"""Admin analytics Pydantic v2 schemas."""

from __future__ import annotations

from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel


class OverviewMetricsResponse(BaseModel):
    total_revenue: Decimal
    total_orders: int
    total_customers: int
    total_products: int
    low_stock_count: int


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
