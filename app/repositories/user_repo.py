"""Async SQLAlchemy 2.0 repository for Users and RefreshTokens."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import RefreshToken, User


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

    # ------------------------------------------------------------------
    # Refresh Token Rotation & Revocation
    # ------------------------------------------------------------------

    async def create_refresh_token(
        self,
        *,
        user_id: int,
        token_hash: str,
        family_id: str,
        expires_at: datetime,
    ) -> RefreshToken:
        record = RefreshToken(
            user_id=user_id,
            token_hash=token_hash,
            family_id=family_id,
            expires_at=expires_at,
            revoked=False,
        )
        self.session.add(record)
        await self.session.flush()
        return record

    async def get_refresh_token_by_hash(self, token_hash: str) -> Optional[RefreshToken]:
        result = await self.session.execute(
            select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        )
        return result.scalar_one_or_none()

    async def revoke_refresh_token(
        self, token_hash: str, *, replaced_by_hash: Optional[str] = None
    ) -> None:
        now = datetime.now(timezone.utc)
        await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .values(
                revoked=True,
                revoked_at=now,
                replaced_by_hash=replaced_by_hash,
            )
        )
        await self.session.flush()

    async def revoke_token_family(self, family_id: str) -> None:
        now = datetime.now(timezone.utc)
        await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == family_id, RefreshToken.revoked.is_(False))
            .values(revoked=True, revoked_at=now)
        )
        await self.session.flush()

    async def revoke_all_user_tokens(self, user_id: int) -> None:
        now = datetime.now(timezone.utc)
        await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked.is_(False))
            .values(revoked=True, revoked_at=now)
        )
        await self.session.flush()
