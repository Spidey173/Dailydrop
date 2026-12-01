import pytest
from app import create_app
from repositories.product_repository import get_all_products
from repositories.user_repository import get_user_by_email
from repositories.analytics_repository import get_dashboard_stats


@pytest.fixture
def client():
    test_app = create_app("testing")
    test_app.config["WTF_CSRF_ENABLED"] = False
    with test_app.test_client() as client:
        yield client


def test_home_page(client):
    response = client.get("/")
    assert response.status_code == 200


def test_products_seeded():
    products = get_all_products()
    assert len(products) > 200


def test_admin_account_exists():
    admin = get_user_by_email("admin_dailydrop@gmail.com")
    assert admin is not None
    assert admin["role"] == "admin"


def test_dashboard_stats_endpoint():
    stats = get_dashboard_stats()
    assert "total_orders" in stats
    assert "total_users" in stats
    assert "total_products" in stats


def test_app_boots_against_empty_database_without_errors():
    """Verify init_database() and create_app() succeed against an empty database with no demo rows."""
    from core import database

    with database.get_db_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "TRUNCATE TABLE outbox_events, wishlist, order_items, pending_orders, "
                "orders, contact_messages, products, users RESTART IDENTITY CASCADE"
            )

    orig_initialized = database._IS_DB_INITIALIZED
    try:
        database._IS_DB_INITIALIZED = False
        database.init_database()
        assert database._IS_DB_INITIALIZED is True

        booted_app = create_app("testing")
        with booted_app.test_client() as c:
            assert c.get("/healthz").status_code == 200
            assert c.get("/").status_code == 200
    finally:
        database._IS_DB_INITIALIZED = orig_initialized
