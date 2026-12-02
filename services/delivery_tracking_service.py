"""
Delivery tracking and quick-commerce metro SLA resolution service.
Provides deterministic delivery hub city mapping and sub-10-minute delivery tracking curves.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

CITY_SLA_DURATIONS: Dict[str, float] = {
    "Bangalore": 7.2,
    "Delhi NCR": 7.8,
    "Mumbai": 8.1,
    "Hyderabad": 7.9,
    "Pune": 8.4,
    "Chennai": 8.2,
    "Kolkata": 8.5,
    "Ahmedabad": 8.3,
}

SCHEDULE_PROFILES: List[Dict[str, Any]] = [
    # Distinct fulfillment curves tailored per order (all guaranteed strictly under 10 minutes)
    {
        "pack": 1.5,
        "transit": 4.0,
        "target": 7.0,
        "pack_text": "1.5 mins",
        "transit_text": "4 mins",
        "target_text": "7 mins",
    },
    {
        "pack": 2.0,
        "transit": 5.0,
        "target": 8.0,
        "pack_text": "2 mins",
        "transit_text": "5 mins",
        "target_text": "8 mins",
    },
    {
        "pack": 1.0,
        "transit": 3.5,
        "target": 6.0,
        "pack_text": "1 min",
        "transit_text": "3.5 mins",
        "target_text": "6 mins",
    },
    {
        "pack": 2.0,
        "transit": 5.5,
        "target": 9.0,
        "pack_text": "2 mins",
        "transit_text": "5.5 mins",
        "target_text": "9 mins",
    },
    {
        "pack": 1.0,
        "transit": 4.0,
        "target": 7.0,
        "pack_text": "1 min",
        "transit_text": "4 mins",
        "target_text": "7 mins",
    },
    {
        "pack": 1.5,
        "transit": 4.5,
        "target": 8.0,
        "pack_text": "1.5 mins",
        "transit_text": "4.5 mins",
        "target_text": "8 mins",
    },
]

_CITY_KEYWORDS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("delhi", "noida", "gurugram", "gurgaon", "faridabad", "ghaziabad", "ncr"), "Delhi NCR"),
    (("mumbai", "navi mumbai", "thane", "bombay"), "Mumbai"),
    (("hyderabad", "secunderabad", "cyberabad"), "Hyderabad"),
    (("pune", "pcmc"), "Pune"),
    (("chennai", "madras"), "Chennai"),
    (("kolkata", "calcutta"), "Kolkata"),
    (("ahmedabad", "amdavad"), "Ahmedabad"),
    (("bangalore", "bengaluru", "blr"), "Bangalore"),
)


def resolve_delivery_city_and_sla(address: str, city: Optional[str] = None) -> Tuple[str, float]:
    """Resolve delivery metro city from explicit city or address keywords and return its SLA duration."""
    resolved_city = (city or "").strip()
    if not resolved_city:
        addr_lower = (address or "").lower()
        for keywords, metro_city in _CITY_KEYWORDS:
            if any(k in addr_lower for k in keywords):
                resolved_city = metro_city
                break
        if not resolved_city:
            resolved_city = "Bangalore"

    delivery_duration = CITY_SLA_DURATIONS.get(resolved_city, 7.5)
    return resolved_city, delivery_duration


class DeliveryTrackingService:
    """Computes read-only delivery timeline progress and SLA metadata for customer orders."""

    SCHEDULE_PROFILES = SCHEDULE_PROFILES

    @classmethod
    def get_delivery_tracking(
        cls, order_date: Any, current_status: str = "Processing", order_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Authoritative quick-commerce delivery tracker with varied realistic timings strictly under 10 minutes.
        Progression:
          Step 1: Order Placed   (0 -> pack_seconds)
          Step 2: Packing Items  (pack_seconds -> transit_seconds)
          Step 3: On the Way     (transit_seconds -> target_seconds)
          Step 4: Delivered      (target_seconds+ mins, guaranteed < 10 mins)
        """
        if order_id is not None:
            try:
                profile_idx = abs(int(order_id)) % len(cls.SCHEDULE_PROFILES)
            except (ValueError, TypeError):
                profile_idx = 1
        else:
            profile_idx = 1
        profile = cls.SCHEDULE_PROFILES[profile_idx]

        pack_seconds = profile["pack"] * 60.0
        transit_seconds = profile["transit"] * 60.0
        target_seconds = profile["target"] * 60.0
        target_mins_int = int(profile["target"]) if profile["target"].is_integer() else profile["target"]

        step1_time = "0 min"
        step2_time = profile["pack_text"]
        step3_time = profile["transit_text"]
        step4_time = profile["target_text"]
        delivery_duration_text = f"Delivered in {profile['target_text']}"

        if not order_date:
            order_date = datetime.now(timezone.utc)
        elif isinstance(order_date, str):
            try:
                order_date = datetime.fromisoformat(order_date)
            except Exception:
                order_date = datetime.now(timezone.utc)

        if hasattr(order_date, "tzinfo") and order_date.tzinfo:
            order_date_utc = order_date.astimezone(timezone.utc)
        else:
            order_date_utc = order_date.replace(tzinfo=timezone.utc)

        now_utc = datetime.now(timezone.utc)
        elapsed_seconds = max(0.0, (now_utc - order_date_utc).total_seconds())
        remaining_seconds = max(0.0, target_seconds - elapsed_seconds)

        step1_clock = order_date_utc.strftime("%I:%M %p")
        step2_clock = (order_date_utc + timedelta(minutes=profile["pack"])).strftime("%I:%M %p")
        step3_clock = (order_date_utc + timedelta(minutes=profile["transit"])).strftime("%I:%M %p")
        step4_clock = (order_date_utc + timedelta(minutes=profile["target"])).strftime("%I:%M %p")

        if current_status == "Cancelled":
            return {
                "current_step": 0,
                "is_cancelled": True,
                "is_delivered": False,
                "effective_status": "Cancelled",
                "badge_text": "Cancelled",
                "badge_class": "status-cancelled",
                "badge_icon": "fas fa-ban",
                "status_message": "This order was cancelled",
                "progress_percent": 0,
                "elapsed_seconds": int(elapsed_seconds),
                "remaining_seconds": 0,
                "eta_text": "Cancelled",
                "order_date_iso": order_date.isoformat() if hasattr(order_date, "isoformat") else str(order_date),
                "target_minutes": profile["target"],
                "target_seconds": int(target_seconds),
                "pack_seconds": int(pack_seconds),
                "transit_seconds": int(transit_seconds),
                "step1_time": step1_time,
                "step2_time": step2_time,
                "step3_time": step3_time,
                "step4_time": step4_time,
                "step1_clock": step1_clock,
                "step2_clock": step2_clock,
                "step3_clock": step3_clock,
                "step4_clock": step4_clock,
                "delivery_duration_text": delivery_duration_text,
                "is_simulation": True,
            }

        if current_status == "Delivered" or elapsed_seconds >= target_seconds:
            effective_status = "Delivered"
            current_step = 4
            is_delivered = True
            progress_percent = 100
            badge_text = "Delivered"
            badge_class = "status-delivered"
            badge_icon = "fas fa-circle-check"
            status_message = "Delivered to your doorstep"
            eta_text = delivery_duration_text
        elif current_status in ("Out for Delivery", "Shipped") or elapsed_seconds >= transit_seconds:
            effective_status = "Out for Delivery"
            current_step = 3
            is_delivered = False
            progress_percent = min(
                95, 60 + int(((elapsed_seconds - transit_seconds) / max(1.0, target_seconds - transit_seconds)) * 35)
            )
            badge_text = "Out for Delivery"
            badge_class = "status-delivery"
            badge_icon = "fas fa-motorcycle"
            rem_mins = max(1, int(round(remaining_seconds / 60.0)))
            status_message = "Rider is on the way to your address"
            eta_text = f'Arriving in ~{rem_mins} min{"s" if rem_mins > 1 else ""}'
        elif current_status == "Packed" or elapsed_seconds >= pack_seconds:
            effective_status = "Packed"
            current_step = 2
            is_delivered = False
            progress_percent = min(
                58, 25 + int(((elapsed_seconds - pack_seconds) / max(1.0, transit_seconds - pack_seconds)) * 33)
            )
            badge_text = "Packing Order"
            badge_class = "status-packing"
            badge_icon = "fas fa-box-open"
            rem_mins = max(1, int(round(remaining_seconds / 60.0)))
            status_message = "Items packed & quality checked at dark store"
            eta_text = f"Arriving in ~{rem_mins} mins"
        else:
            effective_status = current_status if current_status not in ("Processing", "Created") else "Order Placed"
            current_step = 1
            is_delivered = False
            progress_percent = min(22, 10 + int((elapsed_seconds / max(1.0, pack_seconds)) * 12))
            badge_text = "Order Confirmed"
            badge_class = "status-processing"
            badge_icon = "fas fa-receipt"
            status_message = "Order placed & confirmed with nearby hub"
            eta_text = f"{target_mins_int}-Min Fast Delivery"

        return {
            "current_step": current_step,
            "effective_status": effective_status,
            "is_cancelled": False,
            "is_delivered": is_delivered,
            "badge_text": badge_text,
            "badge_class": badge_class,
            "badge_icon": badge_icon,
            "status_message": status_message,
            "progress_percent": progress_percent,
            "elapsed_seconds": int(elapsed_seconds),
            "remaining_seconds": int(remaining_seconds),
            "eta_text": eta_text,
            "order_date_iso": order_date.isoformat() if hasattr(order_date, "isoformat") else str(order_date),
            "target_minutes": profile["target"],
            "target_seconds": int(target_seconds),
            "pack_seconds": int(pack_seconds),
            "transit_seconds": int(transit_seconds),
            "step1_time": step1_time,
            "step2_time": step2_time,
            "step3_time": step3_time,
            "step4_time": step4_time,
            "step1_clock": step1_clock,
            "step2_clock": step2_clock,
            "step3_clock": step3_clock,
            "step4_clock": step4_clock,
            "delivery_duration_text": delivery_duration_text,
            "is_simulation": True,
        }
