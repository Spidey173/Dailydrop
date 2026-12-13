"""Authentication endpoints: register, login, refresh rotation, and logout."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AuthenticationError
from app.dependencies.auth import get_optional_user
from app.dependencies.rate_limit import rate_limit
from app.models.user import User
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshTokenRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.common import MessageResponse
from app.schemas.user import UserResponse
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _set_auth_cookies(
    response: Response, access_token: str, refresh_token: str, expires_in: int
) -> None:
    settings = get_settings()
    secure = settings.SESSION_COOKIE_SECURE or settings.is_production
    response.set_cookie(
        key="access_token",
        value=access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=expires_in,
        path="/",
    )
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path="/api/v1/auth",
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new customer account",
    dependencies=[Depends(rate_limit(10, 60, "auth_register"))],
)
async def register(
    payload: RegisterRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    service = AuthService(db)
    user, access_token, refresh_token, expires_in = await service.register(
        name=payload.name,
        email=payload.email,
        password=payload.password,
    )
    _set_auth_cookies(response, access_token, refresh_token, expires_in)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate user and issue JWT + refresh token",
    dependencies=[Depends(rate_limit(15, 60, "auth_login"))],
)
async def login(
    payload: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    service = AuthService(db)
    user, access_token, refresh_token, expires_in = await service.authenticate(
        email=payload.email,
        password=payload.password,
    )
    _set_auth_cookies(response, access_token, refresh_token, expires_in)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Rotate refresh token and issue a new JWT access token",
    dependencies=[Depends(rate_limit(20, 60, "auth_refresh"))],
)
async def refresh_token(
    request: Request,
    response: Response,
    payload: Optional[RefreshTokenRequest] = Body(default=None),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    raw_token = (payload.refresh_token if payload else None) or request.cookies.get("refresh_token")
    if not raw_token:
        raise AuthenticationError("Refresh token is required.", code="INVALID_REFRESH_TOKEN")
    service = AuthService(db)
    user, access_token, new_refresh_token, expires_in = await service.rotate_refresh_token(
        raw_token
    )
    _set_auth_cookies(response, access_token, new_refresh_token, expires_in)
    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh_token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/logout",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke refresh token family and clear auth cookies",
)
async def logout(
    request: Request,
    response: Response,
    payload: Optional[LogoutRequest] = Body(default=None),
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    raw_refresh_token = (payload.refresh_token if payload else None) or request.cookies.get(
        "refresh_token"
    )
    service = AuthService(db)
    await service.logout(
        user_id=current_user.id if current_user else None,
        raw_refresh_token=raw_refresh_token,
    )
    response.delete_cookie("access_token", path="/")
    response.delete_cookie("refresh_token", path="/api/v1/auth")
    return MessageResponse(success=True, message="Logged out successfully.")
