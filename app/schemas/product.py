"""Product catalog and admin product management Pydantic v2 schemas."""

from __future__ import annotations

from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.common import PaginationMeta


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    product_id: int
    name: str
    price: Decimal
    category: str
    subcategory: Optional[str] = None
    image_path: Optional[str] = None
    description: Optional[str] = None
    stock: int = Field(..., ge=0)


class ProductListResponse(BaseModel):
    success: bool = True
    products: List[ProductResponse]
    pagination: PaginationMeta


class ProductSearchResponse(BaseModel):
    success: bool = True
    query: str
    count: int
    products: List[ProductResponse]


class ProductCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    price: Decimal = Field(..., gt=0, max_digits=10, decimal_places=2)
    category: str = Field(..., min_length=1, max_length=100)
    subcategory: Optional[str] = Field(default=None, max_length=100)
    image_path: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    stock: int = Field(default=50, ge=0, le=100000)

    @field_validator("name", "category")
    @classmethod
    def strip_required(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be empty.")
        return cleaned


class ProductUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    price: Optional[Decimal] = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    category: Optional[str] = Field(default=None, min_length=1, max_length=100)
    subcategory: Optional[str] = Field(default=None, max_length=100)
    image_path: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    stock: Optional[int] = Field(default=None, ge=0, le=100000)


class ProductPriceUpdateRequest(BaseModel):
    price: Decimal = Field(..., gt=0, max_digits=10, decimal_places=2)


class ProductStockUpdateRequest(BaseModel):
    stock: int = Field(..., ge=0, le=100000)
