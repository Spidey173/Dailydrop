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


def test_repo_hygiene_docs_scripts_and_env_example():
    """F11: verify Makefile lint includes mypy, scripts resolve repo root, .env.example & README are up to date."""
    from pathlib import Path
    import core.utils as utils_mod

    root = Path(__file__).resolve().parent.parent
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    assert "mypy core/ services/ repositories/" in makefile

    run_sh = (root / "scripts" / "run.sh").read_text(encoding="utf-8")
    assert '/.." && pwd' in run_sh

    run_tests_sh = (root / "scripts" / "run_tests.sh").read_text(encoding="utf-8")
    assert "76 automated tests" not in run_tests_sh
    assert "SQLite" not in run_tests_sh

    env_example = (root / ".env.example").read_text(encoding="utf-8")
    assert "ANALYTICS_CACHE_TTL=" in env_example
    assert "DB_TIMEOUT=" not in env_example

    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "LOCAL DEMO ONLY" in readme
    assert "python3 -m migrations.runner" in readme
    assert "outbox_relay.py" in readme
    assert "http://localhost:8025" in readme
    assert "OUTBOX_POLL_INTERVAL_SECONDS" in readme
    assert "SMTP_HOST" in readme
    assert "relay:" in makefile

    from core.config import TestingConfig

    assert "sqlite" not in TestingConfig.DATABASE_URL.lower()
    assert not hasattr(utils_mod, "normalize_phone")
