"""Wishlist endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.common import MessageResponse
from app.schemas.product import ProductResponse
from app.schemas.wishlist import (
    WishlistIdsResponse,
    WishlistListResponse,
    WishlistProductRequest,
    WishlistToggleResponse,
)
from app.services.wishlist_service import WishlistService

router = APIRouter(prefix="/wishlist", tags=["Wishlist"])


@router.get(
    "",
    response_model=WishlistListResponse,
    status_code=status.HTTP_200_OK,
    summary="List all products in the authenticated user's wishlist",
)
async def list_wishlist(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WishlistListResponse:
    service = WishlistService(db)
    items = await service.get_wishlist_items(current_user.id)
    return WishlistListResponse(
        success=True,
        items=[ProductResponse.model_validate(p) for p in items],
        count=len(items),
    )


@router.get(
    "/ids",
    response_model=WishlistIdsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get product IDs in the authenticated user's wishlist",
)
async def get_wishlist_ids(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WishlistIdsResponse:
    service = WishlistService(db)
    ids = await service.get_wishlist_ids(current_user.id)
    return WishlistIdsResponse(success=True, product_ids=ids, ids=ids, count=len(ids))


@router.post(
    "/toggle",
    response_model=WishlistToggleResponse,
    status_code=status.HTTP_200_OK,
    summary="Toggle a product in or out of the user's wishlist",
)
async def toggle_wishlist(
    payload: WishlistProductRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WishlistToggleResponse:
    service = WishlistService(db)
    action, in_wishlist = await service.toggle(current_user.id, payload.product_id)
    return WishlistToggleResponse(
        success=True,
        action=action,
        in_wishlist=in_wishlist,
        product_id=payload.product_id,
    )


@router.post(
    "/remove",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Remove a product from the user's wishlist",
)
async def remove_wishlist_post(
    payload: WishlistProductRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    service = WishlistService(db)
    await service.remove(current_user.id, payload.product_id)
    return MessageResponse(success=True, message="Removed from wishlist.")


@router.delete(
    "/{product_id}",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete a product from the user's wishlist by ID",
)
async def delete_wishlist_item(
    product_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    service = WishlistService(db)
    await service.remove(current_user.id, product_id)
    return MessageResponse(success=True, message="Removed from wishlist.")
