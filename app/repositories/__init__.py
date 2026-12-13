"""Async SQLAlchemy 2.0 repository exports."""

from app.repositories.analytics_repo import AnalyticsRepository
from app.repositories.contact_repo import ContactRepository
from app.repositories.order_repo import OrderRepository
from app.repositories.outbox_repo import OutboxRepository
from app.repositories.product_repo import ProductRepository
from app.repositories.user_repo import UserRepository
from app.repositories.wishlist_repo import WishlistRepository

__all__ = [
    "AnalyticsRepository",
    "ContactRepository",
    "OrderRepository",
    "OutboxRepository",
    "ProductRepository",
    "UserRepository",
    "WishlistRepository",
]
