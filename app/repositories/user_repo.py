"""Async SQLAlchemy 2.0 repository for Users."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: int) -> Optional[User]:
        result = await self.session.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> Optional[User]:
        normalized = email.strip().lower()
        result = await self.session.execute(
            select(User).where(func.lower(User.email) == normalized)
        )
        return result.scalar_one_or_none()

    async def create(
        self, *, name: str, email: str, password_hash: str, role: str = "customer"
    ) -> User:
        user = User(
            name=name.strip(),
            email=email.strip().lower(),
            password=password_hash,
            role=role,
        )
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def update_name(self, user_id: int, name: str) -> Optional[User]:
        user = await self.get_by_id(user_id)
        if user is None:
            return None
        user.name = name.strip()
        user.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def update_password_hash(self, user_id: int, new_hash: str) -> None:
        await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                password=new_hash,
                updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        await self.session.flush()

    async def count_customers(self) -> int:
        result = await self.session.execute(
            select(func.count(User.id)).where(User.role == "customer")
        )
        return int(result.scalar_one() or 0)
