"""
Async Seed Script for DailyDrop PostgreSQL database (SQLAlchemy 2.0 + Argon2id).

Security:
- Contains ZERO hardcoded credentials.
- Requires `ADMIN_INITIAL_PASSWORD` and `DEMO_USER_PASSWORD` in production.
- In local development, reads from env vars or generates ephemeral random passwords
  (logged once at startup for local convenience).

Usage:
    DATABASE_URL=postgresql://localhost:5432/dailydrop python seed.py
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import secrets
import sys
from typing import Optional, Tuple

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import get_settings
from app.core.database import db_manager
from app.core.security import hash_password
from app.models.product import Product
from app.models.user import User

logger = logging.getLogger("dailydrop.seed")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def _resolve_seed_passwords() -> Tuple[str, str]:
    settings = get_settings()
    admin_pw = os.getenv("ADMIN_INITIAL_PASSWORD", "").strip()
    demo_pw = os.getenv("DEMO_USER_PASSWORD", "").strip()

    if settings.is_production:
        if len(admin_pw) < 12:
            raise ValueError(
                "Production seeding requires ADMIN_INITIAL_PASSWORD (>= 12 characters)."
            )
        if len(demo_pw) < 12:
            raise ValueError("Production seeding requires DEMO_USER_PASSWORD (>= 12 characters).")
        return admin_pw, demo_pw

    if not admin_pw:
        admin_pw = f"Admin_{secrets.token_urlsafe(12)}1"
        logger.info("ADMIN_INITIAL_PASSWORD not set; generated ephemeral dev admin password.")
    if not demo_pw:
        demo_pw = f"Demo_{secrets.token_urlsafe(12)}1"
        logger.info("DEMO_USER_PASSWORD not set; generated ephemeral dev demo password.")
    return admin_pw, demo_pw


async def seed_users() -> None:
    admin_password, demo_password = _resolve_seed_passwords()
    admin_email = os.getenv("ADMIN_INITIAL_EMAIL", "admin@dailydrop.com").strip().lower()
    demo_email = os.getenv("DEMO_USER_EMAIL", "demo@dailydrop.com").strip().lower()

    async with db_manager.session_factory() as session:
        existing_admin = (
            await session.execute(select(User).where(User.role == "admin").limit(1))
        ).scalar_one_or_none()
        if existing_admin is None:
            session.add(
                User(
                    name="Admin User",
                    email=admin_email,
                    password=hash_password(admin_password),
                    role="admin",
                )
            )
            logger.info("Seeded admin account (%s).", admin_email)
        else:
            logger.info("Admin account already exists; skipping.")

        existing_demo = (
            await session.execute(select(User).where(func.lower(User.email) == demo_email).limit(1))
        ).scalar_one_or_none()
        if existing_demo is None:
            session.add(
                User(
                    name="Demo Customer",
                    email=demo_email,
                    password=hash_password(demo_password),
                    role="customer",
                )
            )
            logger.info("Seeded demo customer account (%s).", demo_email)
        else:
            logger.info("Demo customer account already exists; skipping.")

        await session.commit()


async def seed_products(seed_file_path: Optional[str] = None) -> int:
    base_dir = Path(__file__).resolve().parent
    if seed_file_path is None:
        json_path = base_dir / "seeds" / "products.json"
        js_path = base_dir / "static" / "js" / "products.js"
        target = json_path if json_path.exists() else js_path
    else:
        target = Path(seed_file_path)

    if not target.exists():
        logger.warning("Products seed file not found at %s", target)
        return 0

    async with db_manager.session_factory() as session:
        count = int(
            (await session.execute(select(func.count(Product.product_id)))).scalar_one() or 0
        )
        if count > 0:
            logger.info("Products table already has %d items; skipping product seed.", count)
            return count

        content = target.read_text(encoding="utf-8")
        if target.suffix == ".json":
            raw_products = json.loads(content)
        else:
            start = content.find("[")
            end = content.rfind("]") + 1
            if start == -1 or end == 0:
                return 0
            raw_products = json.loads(content[start:end])

        for pid, p in enumerate(raw_products, start=1):
            unique_stock = 30 + ((pid * 7) % 65)
            stmt = (
                pg_insert(Product)
                .values(
                    product_id=pid,
                    name=str(p.get("title", "Product"))[:150],
                    price=Decimal(str(p.get("price", "0.00"))).quantize(Decimal("0.01")),
                    category=str(p.get("category", "Grocery"))[:100],
                    subcategory=str(p.get("subcategory", ""))[:100] or None,
                    image_path=str(p.get("image", "/static/product-placeholder.svg"))[:255],
                    description=str(p.get("description", "")) or None,
                    stock=unique_stock,
                )
                .on_conflict_do_nothing(index_elements=["product_id"])
            )
            await session.execute(stmt)

        await session.execute(
            text(
                "SELECT setval(pg_get_serial_sequence('products', 'product_id'), "
                "COALESCE(MAX(product_id), 1)) FROM products;"
            )
        )
        await session.commit()
        logger.info("Seeded %d products into catalog.", len(raw_products))
        return len(raw_products)


async def seed_database() -> None:
    settings = get_settings()
    db_manager.init(settings)
    try:
        await seed_users()
        await seed_products()
    finally:
        await db_manager.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(seed_database())
        sys.exit(0)
    except Exception as exc:
        logger.error("Seeding failed: %s", exc)
        sys.exit(1)
