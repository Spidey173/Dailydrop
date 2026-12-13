"""Product Catalog & Admin Product Management Service."""

from __future__ import annotations

from decimal import Decimal
import io
import math
import os
from pathlib import Path
import secrets
from typing import List, Optional, Tuple

from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import NotFoundError, PayloadTooLargeError, ValidationError
from app.integrations.redis import redis_manager
from app.models.product import Product
from app.repositories.product_repo import ProductRepository

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "GIF"}


class ProductService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = ProductRepository(session)

    async def list_products(
        self,
        *,
        page: int = 1,
        per_page: int = 50,
        category: Optional[str] = None,
        subcategory: Optional[str] = None,
    ) -> Tuple[List[Product], dict]:
        products, total = await self.repo.list_paginated(
            page=page, per_page=per_page, category=category, subcategory=subcategory
        )
        total_pages = math.ceil(total / per_page) if per_page > 0 else 0
        pagination = {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": total_pages,
            "has_next": page < total_pages,
            "has_prev": page > 1,
        }
        return products, pagination

    async def search_products(self, query: str, *, limit: int = 50) -> List[Product]:
        cleaned = (query or "").strip()
        if not cleaned:
            return []
        return await self.repo.search(cleaned, limit=limit)

    async def get_product(self, product_id: int) -> Product:
        product = await self.repo.get_by_id(product_id)
        if product is None:
            raise NotFoundError(f"Product {product_id} not found.", code="PRODUCT_NOT_FOUND")
        return product

    async def create_product(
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
        product = await self.repo.create(
            name=name,
            price=price,
            category=category,
            subcategory=subcategory,
            image_path=image_path or "/static/product-placeholder.svg",
            description=description,
            stock=stock,
        )
        await redis_manager.set_stock(product.product_id, product.stock)
        await redis_manager.invalidate_catalog(product.product_id)
        await redis_manager.invalidate_analytics()
        return product

    async def update_product(self, product_id: int, **fields: object) -> Product:
        product = await self.repo.update(product_id, **fields)
        if product is None:
            raise NotFoundError(f"Product {product_id} not found.", code="PRODUCT_NOT_FOUND")
        await redis_manager.set_stock(product.product_id, product.stock)
        await redis_manager.invalidate_catalog(product.product_id)
        await redis_manager.invalidate_analytics()
        return product

    async def update_price(self, product_id: int, price: Decimal) -> Product:
        return await self.update_product(product_id, price=price)

    async def update_stock(self, product_id: int, stock: int) -> Product:
        return await self.update_product(product_id, stock=int(stock))

    async def delete_product(self, product_id: int) -> None:
        deleted = await self.repo.delete_by_id(product_id)
        if not deleted:
            raise NotFoundError(f"Product {product_id} not found.", code="PRODUCT_NOT_FOUND")
        await redis_manager.delete(redis_manager.stock_key(product_id))
        await redis_manager.invalidate_catalog(product_id)
        await redis_manager.invalidate_analytics()

    @staticmethod
    def validate_and_save_image(filename: str, content: bytes) -> str:
        """
        Validate image size (<= MAX_FILE_SIZE), extension, PIL format, and prevent path traversal.
        Returns relative static path (e.g. 'uploads/<safe_name>').
        """
        settings = get_settings()
        if settings.DISABLE_FILE_UPLOADS:
            raise ValidationError(
                "File uploads are disabled in this environment.", code="UPLOADS_DISABLED"
            )

        if len(content) > settings.MAX_FILE_SIZE:
            raise PayloadTooLargeError("Uploaded file exceeds the 5 MB limit.")

        base_name = os.path.basename(filename or "")
        ext = Path(base_name).suffix.lower()
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            raise ValidationError(
                "Unsupported image extension. Allowed: jpg, jpeg, png, webp, gif.",
                code="INVALID_FILE_TYPE",
            )

        try:
            with Image.open(io.BytesIO(content)) as img:
                img.verify()
                if (img.format or "").upper() not in ALLOWED_IMAGE_FORMATS:
                    raise ValidationError("Invalid image format.", code="INVALID_IMAGE")
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(
                "Uploaded file is not a valid image.", code="INVALID_IMAGE"
            ) from exc

        upload_dir = Path(settings.UPLOAD_FOLDER).resolve()
        upload_dir.mkdir(parents=True, exist_ok=True)
        safe_name = f"prod_{secrets.token_hex(12)}{ext}"
        dest = (upload_dir / safe_name).resolve()
        if not str(dest).startswith(str(upload_dir)):
            raise ValidationError("Invalid upload destination.", code="INVALID_FILE_PATH")

        dest.write_bytes(content)
        return f"uploads/{safe_name}"
