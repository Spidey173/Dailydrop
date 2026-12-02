"""
Regression tests for repositories.analytics_sales.fetch_city_sla exception handling and logging.
"""

from decimal import Decimal
import logging

import psycopg2
import pytest

from core.database import DatabaseError
from repositories.analytics_sales import fetch_city_sla


def test_fetch_city_sla_returns_rows_on_success():
    """fetch_city_sla returns list of city SLA dicts when SQL query succeeds."""

    class _SuccessCursor:
        def execute(self, sql, params=None):
            self.sql = sql

        def fetchall(self):
            return [
                {
                    "city": "Bangalore",
                    "orders": 12,
                    "aov": Decimal("320.50"),
                    "avg_duration": Decimal("7.20"),
                    "sla_pct": Decimal("98.5"),
                }
            ]

    rows = fetch_city_sla(_SuccessCursor())
    assert len(rows) == 1
    assert rows[0]["city"] == "Bangalore"
    assert rows[0]["orders"] == 12
    assert rows[0]["sla_pct"] == Decimal("98.5")


@pytest.mark.parametrize(
    "exc_to_raise",
    [
        psycopg2.OperationalError("connection closed"),
        DatabaseError("query timed out"),
    ],
)
def test_fetch_city_sla_logs_warning_on_db_error_and_returns_empty(caplog, exc_to_raise):
    """Database/psycopg2 errors are logged at WARNING level and safely return []."""

    class _FailingDbCursor:
        def execute(self, sql, params=None):
            raise exc_to_raise

    with caplog.at_level(logging.WARNING, logger="dailydrop.repositories.analytics.sales"):
        rows = fetch_city_sla(_FailingDbCursor())

    assert rows == []
    assert "Failed to fetch city SLA metrics" in caplog.text


def test_fetch_city_sla_does_not_swallow_unexpected_exceptions():
    """Programming/unexpected non-DB errors must propagate instead of being silenced."""

    class _BuggyCursor:
        def execute(self, sql, params=None):
            raise TypeError("unexpected cursor programming bug")

    with pytest.raises(TypeError, match="unexpected cursor programming bug"):
        fetch_city_sla(_BuggyCursor())
