"""Wishlist Service."""

from __future__ import annotations

from typing import List, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models.product import Product
from app.repositories.product_repo import ProductRepository
from app.repositories.wishlist_repo import WishlistRepository


class WishlistService:
    def __init__(self, session: AsyncSession) -> None:
        self.wishlist_repo = WishlistRepository(session)
        self.product_repo = ProductRepository(session)

    async def get_wishlist_ids(self, user_id: int) -> List[int]:
        return await self.wishlist_repo.get_product_ids(user_id)

    async def get_wishlist_items(self, user_id: int) -> List[Product]:
        return await self.wishlist_repo.get_items_with_products(user_id)

    async def toggle(self, user_id: int, product_id: int) -> Tuple[str, bool]:
        if await self.wishlist_repo.exists(user_id, product_id):
            await self.wishlist_repo.remove(user_id, product_id)
            return "removed", False

        product = await self.product_repo.get_by_id(product_id)
        if product is None:
            raise NotFoundError(f"Product {product_id} not found.", code="PRODUCT_NOT_FOUND")
        await self.wishlist_repo.add(user_id, product_id)
        return "added", True

    async def remove(self, user_id: int, product_id: int) -> bool:
        return await self.wishlist_repo.remove(user_id, product_id)
