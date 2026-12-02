"""
Contact service managing contact message processing and saving.
"""

import logging
from typing import Optional, Tuple

import psycopg2
from psycopg2.extras import RealDictCursor

from core.database import DatabaseError, get_db_connection
from core.utils import sanitize_string, validate_contact_data

logger = logging.getLogger(__name__)


class ContactService:
    """Service providing contact message submission handling."""

    @staticmethod
    def submit_message(
        user_id: Optional[int], name: str, email: str, phone: str, subject: str, message: str
    ) -> Tuple[bool, str, Optional[int]]:
        """Validate and store a contact inquiry message."""
        name = sanitize_string(name)
        email = sanitize_string(email)
        subject = sanitize_string(subject)
        message = sanitize_string(message)

        is_valid, error_msg = validate_contact_data(name, email, subject, message)
        if not is_valid:
            return False, error_msg or "Invalid contact submission", None

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO contact_messages (user_id, name, email, phone, subject, message)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (user_id, name, email, phone, subject, message),
                    )
                    message_id = cursor.fetchone()[0]

            logger.info(f"Contact message #{message_id} submitted from {email}")
            return True, "Your message has been sent successfully!", message_id
        except (psycopg2.Error, DatabaseError) as e:
            logger.error(f"Error saving contact message: {e}")
            return False, "Error processing your request. Please try again.", None

    @staticmethod
    def get_all_messages() -> list:
        """Retrieve all contact inquiry messages directly from the database."""
        try:
            with get_db_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("""
                        SELECT id, user_id, name, email, phone, subject, message, timestamp
                        FROM contact_messages
                        ORDER BY timestamp DESC, id DESC
                        """)
                    rows = cursor.fetchall()
                    return [dict(row) for row in rows]
        except (psycopg2.Error, DatabaseError) as e:
            logger.error(f"Error retrieving contact messages: {e}")
            return []

    @staticmethod
    def get_messages_paginated(limit: int = 50, offset: int = 0) -> Tuple[list, int]:
        """Retrieve a paginated slice of contact inquiry messages and total count."""
        try:
            with get_db_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SELECT COUNT(*) AS total FROM contact_messages")
                    count_row = cursor.fetchone()
                    total = int(count_row["total"]) if count_row else 0

                    cursor.execute(
                        """
                        SELECT id, user_id, name, email, phone, subject, message, timestamp
                        FROM contact_messages
                        ORDER BY timestamp DESC, id DESC
                        LIMIT %s OFFSET %s
                        """,
                        (limit, offset),
                    )
                    rows = [dict(row) for row in cursor.fetchall()]
                    return rows, total
        except (psycopg2.Error, DatabaseError) as e:
            logger.error(f"Error retrieving paginated contact messages: {e}")
            return [], 0

    @staticmethod
    def delete_message(message_id: int) -> Tuple[bool, str]:
        """Delete or dismiss a customer contact message by ID."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute("DELETE FROM contact_messages WHERE id = %s", (message_id,))
            logger.info(f"Deleted contact message #{message_id}")
            return True, "Message deleted successfully."
        except (psycopg2.Error, DatabaseError) as e:
            logger.error(f"Error deleting contact message #{message_id}: {e}")
            return False, f"Error deleting message: {e}"
