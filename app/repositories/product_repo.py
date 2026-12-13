"""Async SQLAlchemy 2.0 repository for Products and atomic stock updates."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import asc, delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.product import Product


class ProductRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_paginated(
        self,
        *,
        page: int = 1,
        per_page: int = 50,
        category: Optional[str] = None,
        subcategory: Optional[str] = None,
    ) -> Tuple[List[Product], int]:
        stmt = select(Product)
        count_stmt = select(func.count(Product.product_id))

        if category:
            stmt = stmt.where(func.lower(Product.category) == category.strip().lower())
            count_stmt = count_stmt.where(func.lower(Product.category) == category.strip().lower())
        if subcategory:
            stmt = stmt.where(func.lower(Product.subcategory) == subcategory.strip().lower())
            count_stmt = count_stmt.where(
                func.lower(Product.subcategory) == subcategory.strip().lower()
            )

        total_res = await self.session.execute(count_stmt)
        total = int(total_res.scalar_one() or 0)

        offset = (page - 1) * per_page
        stmt = stmt.order_by(asc(Product.product_id)).offset(offset).limit(per_page)
        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def list_all(self) -> List[Product]:
        result = await self.session.execute(select(Product).order_by(asc(Product.product_id)))
        return list(result.scalars().all())

    async def list_by_category(self, category: str) -> List[Product]:
        result = await self.session.execute(
            select(Product)
            .where(func.lower(Product.category) == category.strip().lower())
            .order_by(asc(Product.product_id))
        )
        return list(result.scalars().all())

    async def search(self, query: str, *, limit: int = 50) -> List[Product]:
        pattern = f"%{query.strip()}%"
        stmt = (
            select(Product)
            .where(
                or_(
                    Product.name.ilike(pattern),
                    Product.category.ilike(pattern),
                    Product.subcategory.ilike(pattern),
                    Product.description.ilike(pattern),
                )
            )
            .order_by(asc(Product.product_id))
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_id(self, product_id: int) -> Optional[Product]:
        result = await self.session.execute(select(Product).where(Product.product_id == product_id))
        return result.scalar_one_or_none()

    async def get_by_ids(self, product_ids: Iterable[int]) -> Dict[int, Product]:
        ids = sorted({int(pid) for pid in product_ids})
        if not ids:
            return {}
        result = await self.session.execute(select(Product).where(Product.product_id.in_(ids)))
        return {p.product_id: p for p in result.scalars().all()}

    async def get_by_name(self, name: str) -> Optional[Product]:
        result = await self.session.execute(
            select(Product).where(func.lower(Product.name) == name.strip().lower()).limit(1)
        )
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        name: str,
        price: Decimal,
        category: str,
        subcategory: Optional[str] = None,
        image_path: Optional[str] = None,
        description: Optional[str] = None,
        stock: int = 50,
    ) -> Product:
        product = Product(
            name=name.strip(),
            price=price,
            category=category.strip(),
            subcategory=subcategory.strip() if subcategory else None,
            image_path=image_path,
            description=description,
            stock=int(stock),
        )
        self.session.add(product)
        await self.session.flush()
        await self.session.refresh(product)
        return product

    async def update(self, product_id: int, **fields: object) -> Optional[Product]:
        product = await self.get_by_id(product_id)
        if product is None:
            return None
        for key, value in fields.items():
            if value is not None and hasattr(product, key):
                setattr(product, key, value)
        await self.session.flush()
        await self.session.refresh(product)
        return product

    async def update_price(self, product_id: int, price: Decimal) -> Optional[Product]:
        return await self.update(product_id, price=price)

    async def update_stock(self, product_id: int, stock: int) -> Optional[Product]:
        return await self.update(product_id, stock=int(stock))

    async def delete_by_id(self, product_id: int) -> bool:
        result = await self.session.execute(delete(Product).where(Product.product_id == product_id))
        await self.session.flush()
        return (int(getattr(result, "rowcount", 0) or 0) or 0) > 0

    async def get_low_stock_products(self, threshold: int = 10) -> List[Product]:
        """Return products with stock <= threshold (explicitly preserving stock == 0)."""
        result = await self.session.execute(
            select(Product)
            .where(Product.stock <= threshold)
            .order_by(asc(Product.stock), asc(Product.product_id))
        )
        return list(result.scalars().all())

    async def atomic_decrement_stock(self, product_id: int, quantity: int) -> Optional[int]:
        """
        Atomically decrement stock in PostgreSQL with row-level concurrency safety.
        Returns the new remaining stock if sufficient stock existed, or None otherwise.
        """
        result = await self.session.execute(
            text(
                "UPDATE products SET stock = stock - :qty "
                "WHERE product_id = :pid AND stock >= :qty "
                "RETURNING stock"
            ),
            {"qty": int(quantity), "pid": int(product_id)},
        )
        row = result.fetchone()
        return int(row[0]) if row is not None else None

    async def atomic_increment_stock(self, product_id: int, quantity: int) -> Optional[int]:
        """Atomically restore stock in PostgreSQL (e.g., on rollback or cancellation)."""
        result = await self.session.execute(
            update(Product)
            .where(Product.product_id == int(product_id))
            .values(stock=Product.stock + int(quantity))
            .returning(Product.stock)
        )
        row = result.fetchone()
        return int(row[0]) if row is not None else None
