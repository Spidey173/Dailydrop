"""
Unit and integration tests for ContactService (cache removal & database error handling).
"""

from unittest.mock import patch

import psycopg2
import pytest

from core.database import DatabaseError, get_db_connection
import services.contact_service as contact_service_module
from services.contact_service import ContactService


def test_contact_service_has_no_process_local_cache():
    """Verify _CONTACT_CACHE mechanism has been completely removed."""
    assert not hasattr(contact_service_module, "_CONTACT_CACHE")
    assert not hasattr(contact_service_module, "_CONTACT_CACHE_TIME")
    assert not hasattr(contact_service_module, "_CONTACT_CACHE_TTL")


def test_contact_messages_read_fresh_from_db_without_stale_cache():
    """
    Submitting, deleting, or out-of-band DB changes (simulating another Gunicorn worker)
    must be immediately visible to get_all_messages() without stale cached results.
    """
    assert ContactService.get_all_messages() == []

    # 1. Submit via service
    ok, _, msg_id = ContactService.submit_message(
        user_id=None,
        name="Worker One",
        email="worker1@example.com",
        phone="9876543210",
        subject="Order Help",
        message="Need help with delivery",
    )
    assert ok is True
    assert msg_id is not None

    msgs = ContactService.get_all_messages()
    assert len(msgs) == 1
    assert msgs[0]["id"] == msg_id
    assert msgs[0]["email"] == "worker1@example.com"

    # 2. Simulate another worker inserting directly into PostgreSQL
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO contact_messages (user_id, name, email, phone, subject, message)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (None, "Worker Two", "worker2@example.com", "9123456780", "Stock Query", "Inserted by worker 2"),
            )
            worker2_id = cur.fetchone()[0]

    msgs_after_insert = ContactService.get_all_messages()
    assert [m["id"] for m in msgs_after_insert] == [worker2_id, msg_id]

    # 3. Delete via service and confirm immediate removal
    del_ok, _ = ContactService.delete_message(msg_id)
    assert del_ok is True

    msgs_after_delete = ContactService.get_all_messages()
    assert [m["id"] for m in msgs_after_delete] == [worker2_id]

    # 4. Simulate another worker deleting directly in PostgreSQL
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM contact_messages WHERE id = %s", (worker2_id,))

    assert ContactService.get_all_messages() == []


def test_contact_service_handles_db_errors_and_reraises_unexpected():
    """Database/psycopg2 errors return safe fallbacks; unexpected exceptions are not swallowed."""
    with patch(
        "services.contact_service.get_db_connection",
        side_effect=psycopg2.OperationalError("db down"),
    ):
        assert ContactService.get_all_messages() == []
        assert ContactService.get_messages_paginated(limit=10, offset=0) == ([], 0)
        ok_del, err_del = ContactService.delete_message(123)
        assert ok_del is False
        assert "Error deleting message" in err_del

    with patch(
        "services.contact_service.get_db_connection",
        side_effect=DatabaseError("pool exhausted"),
    ):
        ok_sub, err_sub, msg_id = ContactService.submit_message(
            None, "Test", "test@example.com", "9876543210", "Subj", "Hello world"
        )
        assert ok_sub is False
        assert msg_id is None
        assert "Error processing your request" in err_sub

    with patch(
        "services.contact_service.get_db_connection",
        side_effect=RuntimeError("unexpected bug"),
    ):
        with pytest.raises(RuntimeError, match="unexpected bug"):
            ContactService.get_all_messages()
        with pytest.raises(RuntimeError, match="unexpected bug"):
            ContactService.delete_message(123)
