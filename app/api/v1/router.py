"""Aggregated API v1 router mounted at /api/v1."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints import (
    admin,
    analytics,
    auth,
    cart,
    checkout,
    contact,
    orders,
    payments,
    products,
    users,
    webhooks,
    wishlist,
)

api_v1_router = APIRouter(prefix="/api/v1")

api_v1_router.include_router(auth.router)
api_v1_router.include_router(users.router)
api_v1_router.include_router(products.router)
api_v1_router.include_router(cart.router)
api_v1_router.include_router(wishlist.router)
api_v1_router.include_router(checkout.router)
api_v1_router.include_router(orders.router)
api_v1_router.include_router(payments.router)
api_v1_router.include_router(webhooks.router)
api_v1_router.include_router(admin.router)
api_v1_router.include_router(analytics.router)
api_v1_router.include_router(contact.router)
