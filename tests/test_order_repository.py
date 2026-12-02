"""
Unit tests for repositories.order_repository.save_pending_order exception handling and upsert behavior.
"""

from unittest.mock import patch
import psycopg2
import pytest

from repositories.order_repository import get_pending_order, save_pending_order


def test_save_pending_order_upserts_cleanly_on_conflict():
    """save_pending_order uses PostgreSQL ON CONFLICT DO UPDATE without SQLite fallbacks."""
    rzp_id = "order_upsert_test_001"
    ok1 = save_pending_order(
        razorpay_order_id=rzp_id,
        user_id=2,
        full_name="Initial Name",
        phone_number="9876543210",
        address="123 First St",
        products=[{"product_id": 1, "quantity": 1}],
        total_amount=100.0,
        city="Bengaluru",
    )
    assert ok1 is True

    ok2 = save_pending_order(
        razorpay_order_id=rzp_id,
        user_id=2,
        full_name="Updated Name",
        phone_number="9876543210",
        address="456 Second St",
        products=[{"product_id": 1, "quantity": 2}],
        total_amount=200.0,
        city="Mumbai",
    )
    assert ok2 is True

    row = get_pending_order(rzp_id)
    assert row is not None
    assert row["full_name"] == "Updated Name"
    assert row["address"] == "456 Second St"
    assert row["city"] == "Mumbai"
    assert float(row["total_amount"]) == 200.0


def test_save_pending_order_handles_db_errors_and_reraises_unexpected():
    """Specific psycopg2 errors return False; unexpected exceptions are logged and re-raised."""
    with patch(
        "repositories.order_repository.get_db_connection",
        side_effect=psycopg2.OperationalError("connection dropped"),
    ):
        assert (
            save_pending_order(
                razorpay_order_id="order_db_err_001",
                user_id=2,
                full_name="DB Err",
                phone_number="9876543210",
                address="Addr",
                products=[],
                total_amount=50.0,
            )
            is False
        )

    with patch(
        "repositories.order_repository.get_db_connection",
        side_effect=RuntimeError("unexpected bug"),
    ):
        with pytest.raises(RuntimeError, match="unexpected bug"):
            save_pending_order(
                razorpay_order_id="order_unexpected_001",
                user_id=2,
                full_name="Bug User",
                phone_number="9876543210",
                address="Addr",
                products=[],
                total_amount=50.0,
            )
