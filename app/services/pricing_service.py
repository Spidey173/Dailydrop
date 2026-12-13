"""
Authoritative Pricing & Cart Evaluation Service.

Never trusts client-submitted prices: every unit price is loaded from the PostgreSQL
product catalog using Decimal arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, List, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ValidationError
from app.repositories.product_repo import ProductRepository

FREE_DELIVERY_THRESHOLD = Decimal("499.00")
STANDARD_DELIVERY_FEE = Decimal("29.00")


@dataclass
class PricedLineItem:
    product_id: int
    product_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal
    available_stock: int
    image_path: str | None = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "product_id": self.product_id,
            "product_name": self.product_name,
            "name": self.product_name,
            "unit_price": str(self.unit_price),
            "price": str(self.unit_price),
            "quantity": self.quantity,
            "line_total": str(self.line_total),
            "available_stock": self.available_stock,
            "image_path": self.image_path,
        }


@dataclass
class PricedCart:
    items: List[PricedLineItem]
    subtotal: Decimal
    delivery_fee: Decimal
    total_amount: Decimal
    summary_text: str

    @property
    def total_paise(self) -> int:
        return int((self.total_amount * Decimal("100")).quantize(Decimal("1")))

    @property
    def all_in_stock(self) -> bool:
        return all(item.available_stock >= item.quantity for item in self.items)


class PricingService:
    def __init__(self, session: AsyncSession) -> None:
        self.product_repo = ProductRepository(session)

    async def evaluate_items(
        self, raw_items: Sequence[Dict[str, Any]], *, include_delivery_fee: bool = False
    ) -> PricedCart:
        """
        Resolve products from PostgreSQL, coalesce duplicate product IDs, and compute
        authoritative Decimal totals.
        """
        if not raw_items:
            raise ValidationError("Cart cannot be empty.", code="EMPTY_CART")

        # Coalesce duplicate entries by product_id (or resolve by product name)
        qty_by_pid: Dict[int, int] = {}
        for entry in raw_items:
            qty = int(entry.get("quantity", 0))
            if qty <= 0 or qty > 100:
                raise ValidationError(
                    "Each item quantity must be between 1 and 100.", code="INVALID_QUANTITY"
                )
            pid = entry.get("product_id") or entry.get("id")
            if pid is not None:
                pid_int = int(pid)
                qty_by_pid[pid_int] = qty_by_pid.get(pid_int, 0) + qty
            elif entry.get("name"):
                product = await self.product_repo.get_by_name(str(entry["name"]))
                if product is None:
                    raise NotFoundError(
                        f"Product '{entry['name']}' not found.", code="PRODUCT_NOT_FOUND"
                    )
                qty_by_pid[product.product_id] = qty_by_pid.get(product.product_id, 0) + qty
            else:
                raise ValidationError(
                    "Each cart item must specify product_id.", code="INVALID_CART_ITEM"
                )

        products_map = await self.product_repo.get_by_ids(qty_by_pid.keys())
        missing_ids = [pid for pid in sorted(qty_by_pid.keys()) if pid not in products_map]
        if missing_ids:
            raise NotFoundError(f"Product(s) not found: {missing_ids}", code="PRODUCT_NOT_FOUND")

        priced_items: List[PricedLineItem] = []
        subtotal = Decimal("0.00")
        summary_parts: List[str] = []

        for pid in sorted(qty_by_pid.keys()):
            product = products_map[pid]
            qty = qty_by_pid[pid]
            unit_price = Decimal(str(product.price)).quantize(Decimal("0.01"))
            line_total = (unit_price * Decimal(qty)).quantize(Decimal("0.01"))
            subtotal += line_total
            priced_items.append(
                PricedLineItem(
                    product_id=product.product_id,
                    product_name=product.name,
                    unit_price=unit_price,
                    quantity=qty,
                    line_total=line_total,
                    available_stock=int(product.stock),
                    image_path=product.image_path,
                )
            )
            summary_parts.append(f"{product.name} (x{qty})")

        delivery_fee = Decimal("0.00")
        if (
            include_delivery_fee
            and subtotal > Decimal("0.00")
            and subtotal < FREE_DELIVERY_THRESHOLD
        ):
            delivery_fee = STANDARD_DELIVERY_FEE

        total_amount = (subtotal + delivery_fee).quantize(Decimal("0.01"))
        return PricedCart(
            items=priced_items,
            subtotal=subtotal,
            delivery_fee=delivery_fee,
            total_amount=total_amount,
            summary_text=", ".join(summary_parts),
        )
