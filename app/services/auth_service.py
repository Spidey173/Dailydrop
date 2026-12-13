"""
Authentication & Token Lifecycle Service.

Implements:
- Registration & login with Argon2id hashing and transparent parameter rehash upgrade.
- Short-lived JWT access tokens (HS256/HS384/HS512 allowlist).
- Opaque refresh tokens stored as SHA-256 hashes in PostgreSQL with rotation and reuse detection.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Optional, Tuple
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.user import User
from app.repositories.user_repo import UserRepository

logger = logging.getLogger(__name__)


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)

    async def register(
        self, *, name: str, email: str, password: str, role: str = "customer"
    ) -> Tuple[User, str, str, int]:
        existing = await self.user_repo.get_by_email(email)
        if existing is not None:
            raise ConflictError(
                "An account with this email already exists.",
                code="EMAIL_ALREADY_EXISTS",
            )

        password_hash = hash_password(password)
        user = await self.user_repo.create(
            name=name,
            email=email,
            password_hash=password_hash,
            role=role,
        )
        access_token, refresh_token, expires_in = await self._issue_token_pair(user)
        return user, access_token, refresh_token, expires_in

    async def authenticate(
        self, *, email: str, password: str, require_admin: bool = False
    ) -> Tuple[User, str, str, int]:
        user = await self.user_repo.get_by_email(email)
        if user is None:
            raise AuthenticationError("Invalid email or password.", code="INVALID_CREDENTIALS")

        is_valid, needs_rehash = verify_password(password, user.password)
        if not is_valid:
            raise AuthenticationError("Invalid email or password.", code="INVALID_CREDENTIALS")

        if require_admin and user.role != "admin":
            raise AuthenticationError("Admin credentials required.", code="ADMIN_REQUIRED")

        if needs_rehash:
            await self.user_repo.update_password_hash(user.id, hash_password(password))

        access_token, refresh_token, expires_in = await self._issue_token_pair(user)
        return user, access_token, refresh_token, expires_in

    async def rotate_refresh_token(self, raw_refresh_token: str) -> Tuple[User, str, str, int]:
        """
        Rotate a refresh token:
        - If the token is already revoked (token reuse attack!), revoke the ENTIRE token family
          immediately and raise AuthenticationError.
        - If expired or unknown, raise AuthenticationError.
        - Otherwise revoke the old token and issue a fresh access + refresh pair in the same family.
        """
        token_hash = hash_token(raw_refresh_token)
        record = await self.user_repo.get_refresh_token_by_hash(token_hash)
        if record is None:
            raise AuthenticationError("Invalid refresh token.", code="INVALID_REFRESH_TOKEN")

        if record.revoked:
            logger.warning(
                "Refresh token reuse detected for user_id=%s family_id=%s; revoking family.",
                record.user_id,
                record.family_id,
            )
            await self.user_repo.revoke_token_family(record.family_id)
            await self.session.commit()
            raise AuthenticationError(
                "Refresh token reuse detected. All sessions in this family have been revoked.",
                code="REFRESH_TOKEN_REUSED",
            )

        now = datetime.now(timezone.utc)
        expires_at = record.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            await self.user_repo.revoke_refresh_token(token_hash)
            await self.session.commit()
            raise AuthenticationError("Refresh token has expired.", code="REFRESH_TOKEN_EXPIRED")

        user = await self.user_repo.get_by_id(record.user_id)
        if user is None:
            await self.user_repo.revoke_token_family(record.family_id)
            await self.session.commit()
            raise AuthenticationError(
                "User account no longer exists.", code="INVALID_REFRESH_TOKEN"
            )

        new_raw_refresh, new_hash = generate_refresh_token()
        settings = get_settings()
        new_expires = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        await self.user_repo.revoke_refresh_token(token_hash, replaced_by_hash=new_hash)
        await self.user_repo.create_refresh_token(
            user_id=user.id,
            token_hash=new_hash,
            family_id=record.family_id,
            expires_at=new_expires,
        )

        access_token, expires_in = create_access_token(
            user_id=user.id, email=user.email, role=user.role, name=user.name
        )
        return user, access_token, new_raw_refresh, expires_in

    async def logout(
        self, *, user_id: Optional[int] = None, raw_refresh_token: Optional[str] = None
    ) -> None:
        if raw_refresh_token:
            token_hash = hash_token(raw_refresh_token)
            record = await self.user_repo.get_refresh_token_by_hash(token_hash)
            if record is not None:
                await self.user_repo.revoke_token_family(record.family_id)
                return
        if user_id is not None:
            await self.user_repo.revoke_all_user_tokens(user_id)

    async def _issue_token_pair(
        self, user: User, *, family_id: Optional[str] = None
    ) -> Tuple[str, str, int]:
        settings = get_settings()
        access_token, expires_in = create_access_token(
            user_id=user.id, email=user.email, role=user.role, name=user.name
        )
        raw_refresh, token_hash = generate_refresh_token()
        expires_at = datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        await self.user_repo.create_refresh_token(
            user_id=user.id,
            token_hash=token_hash,
            family_id=family_id or uuid.uuid4().hex,
            expires_at=expires_at,
        )
        return access_token, raw_refresh, expires_in
