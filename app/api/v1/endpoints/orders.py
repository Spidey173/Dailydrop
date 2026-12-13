"""Customer order history, detail, and live tracking endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.order import OrderListResponse, OrderResponse, OrderStatusResponse
from app.services.order_service import OrderService

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.get(
    "",
    response_model=OrderListResponse,
    status_code=status.HTTP_200_OK,
    summary="List orders belonging to the authenticated user",
)
async def list_my_orders(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrderListResponse:
    service = OrderService(db)
    orders = await service.list_user_orders(current_user.id)
    return OrderListResponse(
        success=True,
        orders=[OrderResponse.model_validate(o) for o in orders],
    )


@router.get(
    "/{order_id}",
    response_model=OrderResponse,
    status_code=status.HTTP_200_OK,
    summary="Get details for a specific order",
)
async def get_order(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrderResponse:
    service = OrderService(db)
    order = await service.get_order(
        order_id,
        requesting_user_id=current_user.id,
        is_admin=current_user.role == "admin",
    )
    return OrderResponse.model_validate(order)


@router.get(
    "/{order_id}/status",
    response_model=OrderStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Get real-time delivery status and progress for an order",
)
async def get_order_status(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrderStatusResponse:
    service = OrderService(db)
    data = await service.get_order_status_tracking(
        order_id,
        requesting_user_id=current_user.id,
        is_admin=current_user.role == "admin",
    )
    return OrderStatusResponse(**data)


@router.post(
    "/{order_id}/cancel",
    response_model=OrderResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel an active order and atomically restore product inventory",
)
async def cancel_order(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrderResponse:
    service = OrderService(db)
    order = await service.cancel_user_order(
        order_id,
        requesting_user_id=current_user.id,
        is_admin=current_user.role == "admin",
    )
    return OrderResponse.model_validate(order)


@router.post(
    "/{order_id}/delivery-sync",
    response_model=OrderStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Synchronize elapsed delivery SLA and mark delivered when complete",
)
async def sync_order_delivery(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrderStatusResponse:
    service = OrderService(db)
    data = await service.sync_order_delivery(
        order_id,
        requesting_user_id=current_user.id,
        is_admin=current_user.role == "admin",
    )
    return OrderStatusResponse(**data)
