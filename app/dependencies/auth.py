"""FastAPI authentication, RBAC, and CSRF dependencies."""

from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AuthenticationError, AuthorizationError
from app.core.security import PyJWTError, decode_access_token
from app.models.user import User
from app.repositories.user_repo import UserRepository

bearer_scheme = HTTPBearer(auto_error=False)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _verify_csrf_for_cookie_auth(request: Request) -> None:
    """Enforce CSRF token check for state-changing requests authenticated via cookies/session."""
    settings = get_settings()
    if not settings.CSRF_ENABLED:
        return
    if request.method.upper() in _SAFE_METHODS:
        return

    session = request.scope.get("session")
    expected_token = session.get("csrf_token") if isinstance(session, dict) else None
    provided_token = request.headers.get("X-CSRFToken") or request.headers.get("X-CSRF-Token")
    if (
        not expected_token
        or not provided_token
        or not hmac.compare_digest(str(expected_token), str(provided_token))
    ):
        raise AuthorizationError("CSRF token missing or invalid.", code="CSRF_INVALID")


async def _resolve_user_from_request(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials],
    db: AsyncSession,
    *,
    required: bool,
) -> Optional[User]:
    token: Optional[str] = None
    used_cookie_or_session = False

    if credentials and credentials.scheme.lower() == "bearer" and credentials.credentials:
        token = credentials.credentials
    else:
        cookie_token = request.cookies.get("access_token")
        if cookie_token:
            token = cookie_token
            used_cookie_or_session = True

    user_repo = UserRepository(db)

    if token:
        if used_cookie_or_session:
            _verify_csrf_for_cookie_auth(request)
        try:
            payload = decode_access_token(token)
            user_id = int(payload["sub"])
        except (PyJWTError, KeyError, TypeError, ValueError) as exc:
            raise AuthenticationError(
                "Invalid or expired access token.", code="INVALID_TOKEN"
            ) from exc
        user = await user_repo.get_by_id(user_id)
        if user is None:
            raise AuthenticationError("Authenticated user no longer exists.", code="USER_NOT_FOUND")
        return user

    # Fallback to browser Starlette session for server-rendered Jinja2 UI pages
    session = request.scope.get("session")
    if isinstance(session, dict) and session.get("user_id"):
        _verify_csrf_for_cookie_auth(request)
        user = await user_repo.get_by_id(int(session["user_id"]))
        if user is not None:
            return user

    if required:
        raise AuthenticationError("Authentication required.", code="AUTHENTICATION_REQUIRED")
    return None


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    user = await _resolve_user_from_request(request, credentials, db, required=True)
    assert user is not None
    return user


async def get_optional_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    return await _resolve_user_from_request(request, credentials, db, required=False)


async def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise AuthorizationError("Administrator privileges required.", code="ADMIN_REQUIRED")
    return current_user
