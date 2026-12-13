"""
Authentication Service.

Implements:
- Registration & login with Argon2id hashing and transparent parameter rehash upgrade.
- Signed JWT access tokens (HS256/HS384/HS512 allowlist).
"""

from __future__ import annotations

from typing import Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import create_access_token, hash_password, verify_password
from app.models.user import User
from app.repositories.user_repo import UserRepository


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)

    async def register(
        self, *, name: str, email: str, password: str, role: str = "customer"
    ) -> Tuple[User, str, int]:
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
        access_token, expires_in = create_access_token(
            user_id=user.id, email=user.email, role=user.role, name=user.name
        )
        return user, access_token, expires_in

    async def authenticate(
        self, *, email: str, password: str, require_admin: bool = False
    ) -> Tuple[User, str, int]:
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

        access_token, expires_in = create_access_token(
            user_id=user.id, email=user.email, role=user.role, name=user.name
        )
        return user, access_token, expires_in
