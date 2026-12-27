"""
Asynchronous SQLAlchemy 2.0 database engine and session lifecycle management.

- Engine and connection pool are initialized once during FastAPI lifespan.
- Normal business/validation/integrity exceptions roll back the transaction cleanly
  without destroying healthy pooled connections.
- `pool_pre_ping=True` detects and replaces genuinely broken sockets automatically.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
import logging
import os
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class AsyncDatabaseManager:
    """Manages a single SQLAlchemy 2.0 AsyncEngine and async_sessionmaker."""

    def __init__(self) -> None:
        self._engine: Optional[AsyncEngine] = None
        self._session_factory: Optional[async_sessionmaker[AsyncSession]] = None

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError(
                "AsyncDatabaseManager has not been initialized. Call init() during lifespan."
            )
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        if self._session_factory is None:
            raise RuntimeError(
                "AsyncDatabaseManager has not been initialized. Call init() during lifespan."
            )
        return self._session_factory

    def init(
        self, settings: Optional[Settings] = None, *, use_null_pool: bool = False
    ) -> AsyncEngine:
        """Create the AsyncEngine and sessionmaker once per application lifecycle."""
        cfg = settings or get_settings()
        dsn = cfg.async_database_url
        if not dsn:
            raise ValueError(
                "DATABASE_URL must be configured to initialize the async database engine."
            )

        if self._engine is not None:
            return self._engine

        engine_kwargs: dict = {
            "echo": cfg.DB_ECHO,
            "pool_pre_ping": True,
        }
        is_serverless = bool(os.getenv("VERCEL"))
        if use_null_pool or cfg.is_testing or is_serverless:
            # NullPool avoids cross-event-loop connection reuse issues in pytest-asyncio and serverless environments
            engine_kwargs["poolclass"] = NullPool
        else:
            engine_kwargs.update(
                {
                    "pool_size": cfg.DB_POOL_SIZE,
                    "max_overflow": cfg.DB_MAX_OVERFLOW,
                    "pool_timeout": cfg.DB_POOL_TIMEOUT,
                    "pool_recycle": cfg.DB_POOL_RECYCLE,
                }
            )

        self._engine = create_async_engine(dsn, **engine_kwargs)
        self._session_factory = async_sessionmaker(
            bind=self._engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False,
        )
        logger.info(
            "Initialized SQLAlchemy 2.0 AsyncEngine (pool=%s).",
            "NullPool" if use_null_pool or cfg.is_testing else f"size={cfg.DB_POOL_SIZE}",
        )
        return self._engine

    async def dispose(self) -> None:
        """Cleanly close all pooled connections on application shutdown."""
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None
            logger.info("Disposed SQLAlchemy 2.0 AsyncEngine.")

    async def health_check(self) -> bool:
        """Run a lightweight SELECT 1 against PostgreSQL."""
        if self._session_factory is None:
            self.init()
        async with self.session_factory() as session:
            result = await session.execute(text("SELECT 1"))
            return result.scalar_one() == 1

    async def get_session(self) -> AsyncGenerator[AsyncSession, None]:
        """
        FastAPI dependency yielding a managed AsyncSession with explicit transaction boundaries.
        Rolls back cleanly on exception without destroying healthy connections, and always closes the session.
        """
        if self._session_factory is None:
            self.init()
        async with self.session_factory() as session:
            try:
                yield session
                if session.in_transaction():
                    await session.commit()
            except Exception:
                if session.in_transaction():
                    await session.rollback()
                raise


db_manager = AsyncDatabaseManager()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency returning an AsyncSession."""
    async for session in db_manager.get_session():
        yield session
