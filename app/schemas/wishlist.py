"""Wishlist Pydantic v2 schemas."""

from __future__ import annotations

from typing import List

from pydantic import BaseModel, Field

from app.schemas.product import ProductResponse


class WishlistProductRequest(BaseModel):
    product_id: int = Field(..., gt=0)


class WishlistToggleResponse(BaseModel):
    success: bool = True
    action: str = Field(..., examples=["added", "removed"])
    in_wishlist: bool
    product_id: int


class WishlistIdsResponse(BaseModel):
    success: bool = True
    product_ids: List[int]
    ids: List[int] = Field(default_factory=list)
    count: int = 0


class WishlistListResponse(BaseModel):
    success: bool = True
    items: List[ProductResponse]
    count: int
