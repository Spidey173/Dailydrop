"""Async SQLAlchemy 2.0 repository for Wishlist items."""

from __future__ import annotations

from typing import List

from sqlalchemy import delete, desc, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.product import Product
from app.models.wishlist import Wishlist


class WishlistRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_product_ids(self, user_id: int) -> List[int]:
        result = await self.session.execute(
            select(Wishlist.product_id)
            .where(Wishlist.user_id == user_id)
            .order_by(desc(Wishlist.created_at))
        )
        return [int(pid) for pid in result.scalars().all()]

    async def get_items_with_products(self, user_id: int) -> List[Product]:
        result = await self.session.execute(
            select(Product)
            .join(Wishlist, Wishlist.product_id == Product.product_id)
            .where(Wishlist.user_id == user_id)
            .order_by(desc(Wishlist.created_at))
        )
        return list(result.scalars().all())

    async def exists(self, user_id: int, product_id: int) -> bool:
        result = await self.session.execute(
            select(Wishlist.id).where(
                Wishlist.user_id == user_id,
                Wishlist.product_id == product_id,
            )
        )
        return result.scalar_one_or_none() is not None

    async def add(self, user_id: int, product_id: int) -> None:
        stmt = (
            pg_insert(Wishlist)
            .values(user_id=user_id, product_id=product_id)
            .on_conflict_do_nothing(index_elements=["user_id", "product_id"])
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def remove(self, user_id: int, product_id: int) -> bool:
        result = await self.session.execute(
            delete(Wishlist).where(
                Wishlist.user_id == user_id,
                Wishlist.product_id == product_id,
            )
        )
        await self.session.flush()
        return (int(getattr(result, "rowcount", 0) or 0) or 0) > 0
