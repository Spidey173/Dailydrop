"""
Unit and integration tests for modularized OrderService and AnalyticsRepository helpers.
"""

from services.delivery_tracking_service import DeliveryTrackingService, resolve_delivery_city_and_sla
from services.order_service import OrderService
from services.order_status_service import OrderStatusService


def test_resolve_delivery_city_and_sla():
    """Explicit city overrides address keywords; fallback resolves metro hubs and default SLA."""
    assert resolve_delivery_city_and_sla("MG Road, Bangalore", city="Mumbai") == ("Mumbai", 8.1)
    assert resolve_delivery_city_and_sla("Sector 18, Noida") == ("Delhi NCR", 7.8)
    assert resolve_delivery_city_and_sla("Unknown Street, Jaipur") == ("Bangalore", 7.2)


def test_order_service_delegates_tracking_and_status_transitions():
    """OrderService preserves backward-compatible tracking and status-transition APIs."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    direct = DeliveryTrackingService.get_delivery_tracking(now, "Cancelled", order_id=3)
    delegated = OrderService.get_delivery_tracking(now, "Cancelled", order_id=3)
    assert direct["effective_status"] == "Cancelled"
    assert delegated["effective_status"] == "Cancelled"
    assert delegated["is_cancelled"] is True

    ok, msg = OrderStatusService.update_status(order_id=999999, status="InvalidStatus")
    assert ok is False
    assert "Invalid status" in msg

    ok2, msg2 = OrderService.update_status(order_id=999999, status="Packed")
    assert ok2 is False
    assert "not found" in msg2
