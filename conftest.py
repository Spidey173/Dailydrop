"""
Pytest configuration and async fixtures for DailyDrop FastAPI test suite.

Runs against real PostgreSQL 16:
- Uses `TEST_DATABASE_URL` when provided (local or CI services).
- Falls back to Testcontainers (Postgres) automatically when env vars are unset.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from decimal import Decimal
import os
import subprocess
import sys
from typing import Any, Dict, List

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, clear_settings_cache
from app.core.database import db_manager
from app.core.security import create_access_token, hash_password
from app.dependencies.rate_limit import clear_memory_rate_limits
from app.main import create_app
from app.models.product import Product
from app.models.user import User

_TEST_SECRET_KEY = "test-super-secret-key-for-dailydrop-at-least-32-chars"
_TEST_JWT_SECRET = "test-jwt-signing-key-for-dailydrop-at-least-32-chars"


@pytest.fixture(scope="session")
def test_infra_urls() -> Dict[str, str]:
    """Provide PostgreSQL URL, running Alembic upgrade head once per session."""
    db_url = os.environ.get("TEST_DATABASE_URL", "").strip()

    containers: List[Any] = []
    if not db_url:
        from testcontainers.postgres import PostgresContainer

        pg = PostgresContainer("postgres:16-alpine")
        pg.start()
        containers.append(pg)
        db_url = pg.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")

    # Run Alembic migrations against the test database
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env=env,
    )

    yield {"database_url": db_url}

    for container in containers:
        try:
            container.stop()
        except Exception:
            pass


@pytest.fixture(scope="session")
def test_settings(test_infra_urls: Dict[str, str]) -> Settings:
    os.environ["APP_ENV"] = "testing"
    os.environ["TESTING"] = "true"
    os.environ["DATABASE_URL"] = test_infra_urls["database_url"]
    os.environ["SECRET_KEY"] = _TEST_SECRET_KEY
    os.environ["JWT_SECRET_KEY"] = _TEST_JWT_SECRET
    os.environ["RATE_LIMIT_ENABLED"] = "false"
    clear_settings_cache()
    return Settings()


@pytest_asyncio.fixture(scope="function")
async def app_instance(test_settings: Settings):
    """Initialize fresh FastAPI app, async DB engine, and clean tables per test."""
    db_manager.init(test_settings, use_null_pool=True)

    # Clean all tables before each test
    async with db_manager.session_factory() as session:
        await session.execute(
            text(
                "TRUNCATE TABLE idempotency_keys, "
                "contact_messages, wishlist, order_items, orders, "
                "products, users RESTART IDENTITY CASCADE"
            )
        )
        await session.commit()

    clear_memory_rate_limits()

    application = create_app(test_settings)
    yield application

    await db_manager.dispose()


@pytest_asyncio.fixture(scope="function")
async def client(app_instance) -> AsyncGenerator[httpx.AsyncClient, None]:
    transport = httpx.ASGITransport(app=app_instance)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest_asyncio.fixture(scope="function")
async def db_session(app_instance) -> AsyncGenerator[AsyncSession, None]:
    async with db_manager.session_factory() as session:
        yield session


@pytest_asyncio.fixture(scope="function")
async def customer_auth(app_instance) -> Dict[str, Any]:
    async with db_manager.session_factory() as session:
        user = User(
            name="Alice Customer",
            email="alice@dailydrop.test",
            password=hash_password("CustomerPass1"),
            role="customer",
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)

    token, _ = create_access_token(
        user_id=user.id, email=user.email, role=user.role, name=user.name
    )
    return {"user": user, "token": token, "headers": {"Authorization": f"Bearer {token}"}}


@pytest_asyncio.fixture(scope="function")
async def second_customer_auth(app_instance) -> Dict[str, Any]:
    async with db_manager.session_factory() as session:
        user = User(
            name="Bob Customer",
            email="bob@dailydrop.test",
            password=hash_password("CustomerPass2"),
            role="customer",
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)

    token, _ = create_access_token(
        user_id=user.id, email=user.email, role=user.role, name=user.name
    )
    return {"user": user, "token": token, "headers": {"Authorization": f"Bearer {token}"}}


@pytest_asyncio.fixture(scope="function")
async def admin_auth(app_instance) -> Dict[str, Any]:
    async with db_manager.session_factory() as session:
        admin = User(
            name="Admin User",
            email="admin@dailydrop.test",
            password=hash_password("AdminPass123"),
            role="admin",
        )
        session.add(admin)
        await session.commit()
        await session.refresh(admin)

    token, _ = create_access_token(
        user_id=admin.id, email=admin.email, role=admin.role, name=admin.name
    )
    return {"user": admin, "token": token, "headers": {"Authorization": f"Bearer {token}"}}


@pytest_asyncio.fixture(scope="function")
async def seeded_products(app_instance) -> List[Product]:
    items = [
        Product(
            name="Organic Alphonso Mangoes",
            price=Decimal("249.00"),
            category="Fruits & Vegetables",
            subcategory="Fresh Fruits",
            image_path="images/mango.png",
            description="Sweet Ratnagiri Alphonso mangoes",
            stock=25,
        ),
        Product(
            name="A2 Desi Cow Milk 1L",
            price=Decimal("85.50"),
            category="Dairy & Bakery",
            subcategory="Milk",
            image_path="images/milk.png",
            description="Farm fresh A2 milk",
            stock=10,
        ),
        Product(
            name="Limited Flash Drop Coffee",
            price=Decimal("399.00"),
            category="Snacks & Beverages",
            subcategory="Coffee",
            image_path="images/coffee.png",
            description="Small-batch artisanal roast",
            stock=3,
        ),
        Product(
            name="Sold Out Avocado Pack",
            price=Decimal("199.00"),
            category="Fruits & Vegetables",
            subcategory="Exotic",
            image_path="images/avocado.png",
            description="Currently out of stock",
            stock=0,
        ),
    ]
    async with db_manager.session_factory() as session:
        session.add_all(items)
        await session.commit()
        for p in items:
            await session.refresh(p)
    return items
