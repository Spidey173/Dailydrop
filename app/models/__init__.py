"""SQLAlchemy 2.0 Declarative ORM Base and model exports."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Shared SQLAlchemy 2.0 declarative base for all DailyDrop ORM models."""


from app.models.contact import ContactMessage
from app.models.idempotency import IdempotencyKey
from app.models.order import Order, OrderItem, PendingOrder
from app.models.outbox import OutboxEvent
from app.models.product import Product
from app.models.user import RefreshToken, User
from app.models.wishlist import Wishlist

__all__ = [
    "Base",
    "User",
    "RefreshToken",
    "Product",
    "Order",
    "OrderItem",
    "PendingOrder",
    "Wishlist",
    "ContactMessage",
    "IdempotencyKey",
    "OutboxEvent",
]
