"""Public product catalog endpoints."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.schemas.common import PaginationMeta
from app.schemas.product import (
    ProductListResponse,
    ProductResponse,
    ProductSearchResponse,
)
from app.services.product_service import ProductService

router = APIRouter(prefix="/products", tags=["Products"])


@router.get(
    "",
    response_model=ProductListResponse,
    status_code=status.HTTP_200_OK,
    summary="List products with pagination and optional category filters",
)
async def list_products(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=50, ge=1, le=500),
    category: Optional[str] = Query(default=None, max_length=100),
    subcategory: Optional[str] = Query(default=None, max_length=100),
    db: AsyncSession = Depends(get_db),
) -> ProductListResponse:
    service = ProductService(db)
    products, pagination = await service.list_products(
        page=page, per_page=per_page, category=category, subcategory=subcategory
    )
    return ProductListResponse(
        success=True,
        products=[ProductResponse.model_validate(p) for p in products],
        pagination=PaginationMeta(**pagination),
    )


@router.get(
    "/search",
    response_model=ProductSearchResponse,
    status_code=status.HTTP_200_OK,
    summary="Search products by name, category, subcategory, or description",
)
async def search_products(
    q: str = Query(default="", max_length=150),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> ProductSearchResponse:
    service = ProductService(db)
    products = await service.search_products(q, limit=limit)
    return ProductSearchResponse(
        success=True,
        query=q.strip(),
        count=len(products),
        products=[ProductResponse.model_validate(p) for p in products],
    )


@router.get(
    "/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Get a single product by ID",
)
async def get_product(
    product_id: int,
    db: AsyncSession = Depends(get_db),
) -> ProductResponse:
    service = ProductService(db)
    product = await service.get_product(product_id)
    return ProductResponse.model_validate(product)
