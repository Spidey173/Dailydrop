"""Authentication endpoints: register, login, and logout."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.dependencies.rate_limit import rate_limit
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse
from app.schemas.common import MessageResponse
from app.schemas.user import UserResponse
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _set_auth_cookie(response: Response, access_token: str, expires_in: int) -> None:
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
    user, access_token, expires_in = await service.register(
        name=payload.name,
        email=payload.email,
        password=payload.password,
    )
    _set_auth_cookie(response, access_token, expires_in)
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate user and issue JWT access token",
    dependencies=[Depends(rate_limit(15, 60, "auth_login"))],
)
async def login(
    payload: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    service = AuthService(db)
    user, access_token, expires_in = await service.authenticate(
        email=payload.email,
        password=payload.password,
    )
    _set_auth_cookie(response, access_token, expires_in)
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/logout",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Clear auth cookie",
)
async def logout(response: Response) -> MessageResponse:
    response.delete_cookie("access_token", path="/")
    return MessageResponse(success=True, message="Logged out successfully.")
