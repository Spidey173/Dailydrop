"""
Security and Reliability Regression Test Suite.

Verifies:
1. Production configuration rejects insecure/placeholder secret keys.
2. CSRF protection blocks unauthorized state-mutating requests when enabled.
3. Authoritative catalog pricing overrides client-tampered cart prices.
4. Unrestricted file uploads (.exe, .html, .svg) are rejected.
5. Terminal order statuses (Delivered, Cancelled) cannot be reverted.
6. Cross-user idempotency collisions are blocked with HTTP 409.
"""

import io
import pytest
from app import create_app
from core.config import ProductionConfig
from services.payment_service import PaymentService
from services.order_service import OrderService
from services.idempotency_service import IdempotencyService
from core.database import get_db_connection


@pytest.fixture
def auth_client():
    """Client with CSRF enabled and authenticated customer session."""
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = True
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 2
            sess["name"] = "Demo Customer"
            sess["email"] = "demo_dailydrop@gmail.com"
            sess["user_role"] = "customer"
        yield client


@pytest.fixture
def admin_client():
    """Client with CSRF disabled for focused API validation and admin session."""
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["name"] = "Admin User"
            sess["email"] = "admin_dailydrop@gmail.com"
            sess["user_role"] = "admin"
        yield client


# =========================================================================
# 1. Config Validation Tests
# =========================================================================


def test_insecure_secret_key_rejection_in_production():
    """Verify that insecure or placeholder keys fail fast in production."""
    orig_key = ProductionConfig.SECRET_KEY
    orig_db = ProductionConfig.DATABASE_URL
    orig_webhook = ProductionConfig.RAZORPAY_WEBHOOK_SECRET
    orig_rzp_secret = ProductionConfig.RAZORPAY_KEY_SECRET
    try:
        ProductionConfig.DATABASE_URL = "postgresql://localhost/dummy"
        ProductionConfig.RAZORPAY_KEY_SECRET = "rzp_key_secret_test_123"
        ProductionConfig.RAZORPAY_WEBHOOK_SECRET = "rzp_webhook_secret_distinct_456"

        # Test placeholder key rejection
        ProductionConfig.SECRET_KEY = "change-this-to-a-secure-random-secret-key"
        with pytest.raises(ValueError, match="CRITICAL SECURITY CONFIGURATION ERROR"):
            ProductionConfig.validate_config("production")

        # Test short key rejection
        ProductionConfig.SECRET_KEY = "too-short"
        with pytest.raises(ValueError, match="CRITICAL SECURITY CONFIGURATION ERROR"):
            ProductionConfig.validate_config("production")

        # Test valid strong key
        ProductionConfig.SECRET_KEY = "a" * 64
        assert ProductionConfig.validate_config("production") is True

        # F8: Test newly denylisted .env.example and docker-compose placeholder keys
        for placeholder_key in (
            "generate_and_paste_a_secure_random_hex_key_here",
            "dev_secret_key_daily_drop_secure_hash_32chars",
        ):
            ProductionConfig.SECRET_KEY = placeholder_key
            with pytest.raises(ValueError, match="CRITICAL SECURITY CONFIGURATION ERROR"):
                ProductionConfig.validate_config("production")

    finally:
        ProductionConfig.SECRET_KEY = orig_key
        ProductionConfig.DATABASE_URL = orig_db
        ProductionConfig.RAZORPAY_WEBHOOK_SECRET = orig_webhook
        ProductionConfig.RAZORPAY_KEY_SECRET = orig_rzp_secret


def test_seed_refuses_hardcoded_demo_passwords_in_production(monkeypatch):
    """F8: seed_users must refuse missing or hardcoded demo passwords under FLASK_ENV=production."""
    import seed

    monkeypatch.setenv("FLASK_ENV", "production")

    # 1. Missing env vars -> refused
    monkeypatch.delenv("ADMIN_INITIAL_PASSWORD", raising=False)
    monkeypatch.delenv("DEMO_USER_PASSWORD", raising=False)
    with pytest.raises(ValueError, match="ADMIN_INITIAL_PASSWORD"):
        seed.seed_users()

    # 2. Hardcoded demo admin password -> refused
    monkeypatch.setenv("ADMIN_INITIAL_PASSWORD", "Dailydrop@173")
    monkeypatch.setenv("DEMO_USER_PASSWORD", "UniqueProdDemoPass#999")
    with pytest.raises(ValueError, match="ADMIN_INITIAL_PASSWORD"):
        seed.seed_users()

    # 3. Hardcoded demo customer password -> refused
    monkeypatch.setenv("ADMIN_INITIAL_PASSWORD", "UniqueProdAdminPass#999")
    monkeypatch.setenv("DEMO_USER_PASSWORD", "Demouser@123")
    with pytest.raises(ValueError, match="DEMO_USER_PASSWORD"):
        seed.seed_users()


def test_razorpay_webhook_secret_must_be_present_and_distinct_in_production():
    """Verify production config fails fast if RAZORPAY_WEBHOOK_SECRET is missing or equals RAZORPAY_KEY_SECRET."""
    orig_key = ProductionConfig.SECRET_KEY
    orig_db = ProductionConfig.DATABASE_URL
    orig_rzp_secret = ProductionConfig.RAZORPAY_KEY_SECRET
    orig_webhook = ProductionConfig.RAZORPAY_WEBHOOK_SECRET
    try:
        ProductionConfig.SECRET_KEY = "a" * 64
        ProductionConfig.DATABASE_URL = "postgresql://localhost/dummy"
        ProductionConfig.RAZORPAY_KEY_SECRET = "rzp_live_key_secret_123456"

        # 1. Missing webhook secret must fail fast
        ProductionConfig.RAZORPAY_WEBHOOK_SECRET = ""
        with pytest.raises(ValueError, match="RAZORPAY_WEBHOOK_SECRET"):
            ProductionConfig.validate_config("production")

        # 2. Identical webhook secret and key secret must fail fast
        ProductionConfig.RAZORPAY_WEBHOOK_SECRET = "rzp_live_key_secret_123456"
        with pytest.raises(ValueError, match="distinct"):
            ProductionConfig.validate_config("production")

        # 3. Distinct webhook secret passes validation
        ProductionConfig.RAZORPAY_WEBHOOK_SECRET = "whsec_distinct_secret_789012"
        assert ProductionConfig.validate_config("production") is True
    finally:
        ProductionConfig.SECRET_KEY = orig_key
        ProductionConfig.DATABASE_URL = orig_db
        ProductionConfig.RAZORPAY_KEY_SECRET = orig_rzp_secret
        ProductionConfig.RAZORPAY_WEBHOOK_SECRET = orig_webhook


# =========================================================================
# 2. CSRF Enforcement Tests
# =========================================================================


def test_csrf_enforcement_blocks_missing_token_on_mutations(auth_client):
    """Verify that mutating endpoints reject requests lacking CSRF token when CSRF is enabled."""
    # POST /place_order without CSRF token
    res = auth_client.post(
        "/place_order",
        json={
            "full_name": "Test User",
            "phone_number": "1234567890",
            "address": "Test Street",
            "products": [{"name": "Milk", "price": 50.0, "quantity": 1}],
        },
    )
    assert res.status_code == 400
    data = res.get_json()
    assert data["success"] is False
    assert "CSRF" in data["error"]

    # POST /api/v1/wishlist/toggle without CSRF token
    res_wish = auth_client.post("/api/v1/wishlist/toggle", json={"product_id": 1})
    assert res_wish.status_code == 400
    data_wish = res_wish.get_json()
    assert data_wish["success"] is False
    assert "CSRF" in data_wish["error"]


def test_payment_webhook_remains_csrf_exempt(auth_client):
    """Verify that server-to-server Razorpay webhook is CSRF exempt."""
    # Webhook without CSRF should fail on missing signature, NOT on CSRF token
    res = auth_client.post("/api/v1/payment/webhook", json={"event": "payment.captured"})
    assert res.status_code == 400
    data = res.get_json()
    assert "signature" in (data.get("error", "") or data.get("message", "")).lower()


# =========================================================================
# 3. Price Tampering Prevention & DB Pricing
# =========================================================================


def test_authoritative_price_resolution_overrides_client_tampering():
    """Verify that client cannot tamper with product price in checkout."""
    # Insert or update a known product in PostgreSQL test DB
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO products (product_id, name, price, stock, category, image_path, description)
                VALUES (8888, 'Tamper Proof Oil', 400.0, 50, 'Grocery', '/static/grocery/fortune-sunlite-oil.jpeg', 'Test Product')
                ON CONFLICT (product_id) DO UPDATE SET
                    name = EXCLUDED.name, price = EXCLUDED.price, stock = EXCLUDED.stock,
                    category = EXCLUDED.category, image_path = EXCLUDED.image_path, description = EXCLUDED.description
            """)

    # Attacker attempts to checkout with price = 0.50 instead of 400.00
    tampered_cart = [{"id": 8888, "product_id": 8888, "name": "Tamper Proof Oil", "price": 0.50, "quantity": 1}]

    success, msg, subtotal, fee, total = PaymentService.calculate_authoritative_total(tampered_cart)
    assert success is True
    # Server must look up DB price (400.0) + delivery fee (30.0 for orders < 500) = 430.0
    assert subtotal == 400.0
    assert fee == 30.0
    assert total == 430.0
    assert tampered_cart[0]["price"] == 400.0

    # Test OrderService creation preserves authoritative 400.0 price in items
    success, msg, order_id = OrderService.create_order(
        user_id=2,
        full_name="Security Tester",
        phone_number="9876543210",
        address="Test Address",
        products=tampered_cart,
        total_amount=total,
        payment_method="COD",
    )
    assert success is True
    assert order_id is not None

    from repositories.order_repository import get_order_items

    items = get_order_items(order_id)
    assert len(items) == 1
    assert float(items[0]["price"]) == 400.0


# =========================================================================
# 4. File Upload Extension Restrictions
# =========================================================================


def test_admin_upload_rejects_dangerous_extensions(admin_client):
    """Verify that dangerous file types (.svg, .html, .exe) are rejected."""
    # Attempt uploading an SVG file
    svg_data = io.BytesIO(b"<svg onload='alert(1)'></svg>")
    data = {
        "name": "Malicious Product",
        "price": "99.0",
        "category": "Grocery",
        "stock": "10",
        "image_file": (svg_data, "exploit.svg"),
    }
    res = admin_client.post("/api/v1/admin/products/add", data=data, content_type="multipart/form-data")
    assert res.status_code == 400
    res_data = res.get_json()
    assert res_data["success"] is False
    assert "Invalid image format" in res_data["error"]

    # Attempt uploading an HTML file
    html_data = io.BytesIO(b"<html><body>XSS</body></html>")
    data_html = {
        "name": "HTML Product",
        "price": "99.0",
        "category": "Grocery",
        "stock": "10",
        "image_file": (html_data, "malicious.html"),
    }
    res_html = admin_client.post("/api/v1/admin/products/add", data=data_html, content_type="multipart/form-data")
    assert res_html.status_code == 400
    assert "Invalid image format" in res_html.get_json()["error"]


def test_admin_upload_hardening_size_pil_and_traversal(tmp_path, monkeypatch):
    """F7: oversize -> 413; text renamed .png -> 400; valid image -> success; path-traversal filename -> sanitized."""
    from PIL import Image
    from services.product_service import ProductService
    import blueprints.admin as admin_mod

    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["DISABLE_FILE_UPLOADS"] = False
    app.static_folder = str(tmp_path)

    monkeypatch.setattr(
        ProductService,
        "create_product",
        staticmethod(lambda **kw: (True, "Product created", 9999)),
    )
    monkeypatch.setattr(admin_mod, "clear_product_cache", lambda *a, **kw: None)

    def _make_png_bytes() -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), color=(16, 185, 129)).save(buf, format="PNG")
        return buf.getvalue()

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["name"] = "Admin User"
            sess["email"] = "admin_dailydrop@gmail.com"
            sess["user_role"] = "admin"

        # 1. Oversize file (> 5 MB) -> HTTP 413 with JSON error
        oversized = io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * (5 * 1024 * 1024 + 1024))
        res_413 = client.post(
            "/api/v1/admin/products/add",
            data={
                "name": "Huge Image",
                "price": "50.0",
                "category": "Grocery",
                "stock": "10",
                "image_file": (oversized, "huge.png"),
            },
            content_type="multipart/form-data",
        )
        assert res_413.status_code == 413
        assert res_413.get_json()["success"] is False

        # 2. Text file renamed .png -> HTTP 400 (PIL verify rejects it; no raw base64 fallback)
        fake_png = io.BytesIO(b"this is plain text masquerading as a png")
        res_fake = client.post(
            "/api/v1/admin/products/add",
            data={
                "name": "Fake PNG",
                "price": "50.0",
                "category": "Grocery",
                "stock": "10",
                "image_file": (fake_png, "not_an_image.png"),
            },
            content_type="multipart/form-data",
        )
        assert res_fake.status_code == 400
        assert res_fake.get_json()["success"] is False

        # 2b. Valid PNG signature + IHDR + corrupt IDAT CRC (accepted by Image.open(), rejected only by verify()) -> HTTP 400
        corrupt_png = bytearray(_make_png_bytes())
        idat_idx = corrupt_png.find(b"IDAT")
        assert idat_idx != -1
        idat_len = int.from_bytes(corrupt_png[idat_idx - 4 : idat_idx], "big")
        corrupt_png[idat_idx + 4 + idat_len] ^= 0xFF
        res_corrupt = client.post(
            "/api/v1/admin/products/add",
            data={
                "name": "Corrupt CRC PNG",
                "price": "50.0",
                "category": "Grocery",
                "stock": "10",
                "image_file": (io.BytesIO(bytes(corrupt_png)), "corrupt_crc.png"),
            },
            content_type="multipart/form-data",
        )
        assert res_corrupt.status_code == 400
        assert res_corrupt.get_json()["success"] is False

        # 3. Valid PNG image -> HTTP 201 and WebP data URL
        res_ok = client.post(
            "/api/v1/admin/products/add",
            data={
                "name": "Valid Produce",
                "price": "50.0",
                "category": "Grocery",
                "stock": "10",
                "image_file": (io.BytesIO(_make_png_bytes()), "apple.png"),
            },
            content_type="multipart/form-data",
        )
        assert res_ok.status_code == 201
        assert res_ok.get_json()["image_path"].startswith("data:image/webp;base64,")

        # 4. Path-traversal filename -> sanitized inside uploads/ directory only
        res_trav = client.post(
            "/api/v1/admin/products/add",
            data={
                "name": "Traversal Test",
                "price": "50.0",
                "category": "Grocery",
                "stock": "10",
                "image_file": (io.BytesIO(_make_png_bytes()), "../../evil_escape.png"),
            },
            content_type="multipart/form-data",
        )
        assert res_trav.status_code == 201
        uploads_dir = tmp_path / "uploads"
        saved_files = list(uploads_dir.iterdir())
        assert len(saved_files) == 2
        assert all(f.parent == uploads_dir and ".." not in f.name for f in saved_files)
        assert not (tmp_path / "evil_escape.webp").exists()


# =========================================================================
# 5. Terminal Order State Transition Enforcement
# =========================================================================


def test_order_status_terminal_transition_rejection():
    """Verify that orders in Delivered or Cancelled status cannot be modified."""
    # Create test order
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO orders (user_id, full_name, phone_number, address, products_ordered, total_amount, payment_method, status)
                VALUES (2, 'State Transition User', '9999999999', 'Road 1', '[]', 100.0, 'COD', 'Processing')
                RETURNING order_id
            """)
            order_id = cur.fetchone()[0]

    # Valid transition to Delivered
    ok, msg = OrderService.update_status(order_id, "Delivered")
    assert ok is True

    # Invalid transition from Delivered back to Processing
    bad_ok, bad_msg = OrderService.update_status(order_id, "Processing")
    assert bad_ok is False
    assert "Cannot change status of a Delivered order" in bad_msg


# =========================================================================
# 6. Cross-User Idempotency Isolation
# =========================================================================


def test_cross_user_idempotency_collision_prevention():
    """Verify that User B cannot hijack or read cached response of User A's idempotency key."""
    key = "user_isolation_test_key_999"

    # User 1 acquires lock
    can_proceed1, _, _ = IdempotencyService.acquire(key, user_id=1)
    assert can_proceed1 is True

    # User 2 attempts to use same key while in-flight -> 409 Conflict
    can_proceed2, resp2, status2 = IdempotencyService.acquire(key, user_id=2)
    assert can_proceed2 is False
    assert status2 == 409
    assert "belongs to another user" in resp2["message"]

    # Complete request for User 1
    IdempotencyService.complete(key, {"success": True, "order_id": 777}, status_code=200, user_id=1)

    # User 2 attempts to replay User 1's key -> blocked
    can_proceed_replay, replay_resp, replay_status = IdempotencyService.acquire(key, user_id=2)
    assert can_proceed_replay is False
    assert replay_status == 409
    assert "belongs to another user" in replay_resp["message"]

    # User 1 replays their own key -> successfully gets cached response
    can_proceed_owner, owner_resp, owner_status = IdempotencyService.acquire(key, user_id=1)
    assert can_proceed_owner is False
    assert owner_status == 200
    assert owner_resp["order_id"] == 777

    # Cleanup
    IdempotencyService.release(key)


# =========================================================================
# 7. Security Headers, Login Rate Limit, Password Policy & Safe Signature Logs
# =========================================================================


def test_security_headers_present_and_hsts_gated():
    """Verify defensive security headers are set and HSTS is only sent outside debug/testing."""
    app = create_app("testing")
    with app.test_client() as client:
        res = client.get("/healthz")
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
        assert res.headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
        csp = res.headers.get("Content-Security-Policy", "")
        assert "default-src 'self'" in csp
        assert "https://checkout.razorpay.com" in csp
        for old_cdn in ("cdn.jsdelivr.net", "cdnjs.cloudflare.com", "fonts.googleapis.com", "fonts.gstatic.com"):
            assert old_cdn not in csp, f"Unexpected CDN host {old_cdn} in CSP: {csp}"
        assert "Strict-Transport-Security" not in res.headers

    # Simulate production mode (neither debug nor testing)
    app.debug = False
    app.testing = False
    with app.test_client() as client:
        res_prod = client.get("/healthz")
        assert "max-age=31536000" in res_prod.headers.get("Strict-Transport-Security", "")


def test_csp_per_request_nonce_and_no_unsafe_inline_in_script_src():
    """
    Verify CSP emits a unique per-request nonce, forbids 'unsafe-inline' and 'unsafe-eval'
    in script-src, and stamps the exact response nonce onto inline scripts in rendered HTML.
    """
    import re

    app = create_app("testing")
    with app.test_client() as client:
        res1 = client.get("/login")
        res2 = client.get("/login")

    assert res1.status_code == 200
    assert res2.status_code == 200

    csp1 = res1.headers.get("Content-Security-Policy", "")
    csp2 = res2.headers.get("Content-Security-Policy", "")

    def _extract_script_src(csp_header: str) -> str:
        for part in csp_header.split(";"):
            part = part.strip()
            if part.startswith("script-src "):
                return part
        return ""

    script_src_1 = _extract_script_src(csp1)
    script_src_2 = _extract_script_src(csp2)

    assert script_src_1 and script_src_2
    assert "'unsafe-inline'" not in script_src_1
    assert "'unsafe-eval'" not in script_src_1
    assert "object-src 'none'" in csp1
    assert "base-uri 'self'" in csp1
    assert "form-action 'self'" in csp1
    assert "frame-ancestors 'none'" in csp1

    m1 = re.search(r"'nonce-([^']+)'", script_src_1)
    m2 = re.search(r"'nonce-([^']+)'", script_src_2)
    assert m1 and m2
    nonce1, nonce2 = m1.group(1), m2.group(1)
    assert len(nonce1) >= 16
    assert nonce1 != nonce2

    html1 = res1.get_data(as_text=True)
    assert f'<script nonce="{nonce1}"' in html1
    assert f'<style nonce="{nonce1}"' in html1


def test_login_rate_limit_triggers(monkeypatch):
    """Verify /login rate limit triggers after exceeding 10 requests per minute."""
    from services.auth_service import AuthService
    from core.extensions import limiter

    monkeypatch.setattr(
        AuthService,
        "authenticate_user",
        staticmethod(lambda email, password: (False, "Invalid email or password", None)),
    )

    orig_storage_uri = limiter._storage_uri
    orig_enabled = limiter.enabled
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["RATELIMIT_ENABLED"] = True
    app.config["RATELIMIT_STORAGE_URI"] = "memory://"
    limiter._storage_uri = "memory://"
    limiter.enabled = True
    limiter.init_app(app)
    limiter.reset()

    try:
        with app.test_client() as client:
            statuses = []
            for _ in range(11):
                resp = client.post(
                    "/login",
                    json={"email": "ratelimit@example.com", "password": "WrongPassword1"},
                )
                statuses.append(resp.status_code)
            assert 429 in statuses, f"Expected 429 rate limit response, got {statuses}"
    finally:
        try:
            limiter.reset()
        except Exception:
            pass
        limiter._storage_uri = orig_storage_uri
        limiter.enabled = orig_enabled


def test_checkout_endpoints_rate_limit_triggers(monkeypatch):
    """F9: Verify /api/create-order, /api/verify-payment, and /place_order return 429 after 10 requests/min."""
    from core.extensions import limiter
    from services.checkout_service import CheckoutService

    monkeypatch.setattr(CheckoutService, "create_payment_order", staticmethod(lambda **kw: ({"success": False}, 400)))
    monkeypatch.setattr(CheckoutService, "verify_payment", staticmethod(lambda **kw: ({"success": False}, 400)))
    monkeypatch.setattr(CheckoutService, "place_cod_order", staticmethod(lambda **kw: ({"success": False}, 400)))

    orig_storage_uri = limiter._storage_uri
    orig_enabled = limiter.enabled
    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["RATELIMIT_ENABLED"] = True
    app.config["RATELIMIT_STORAGE_URI"] = "memory://"
    limiter._storage_uri = "memory://"
    limiter.enabled = True
    limiter.init_app(app)
    limiter.reset()

    try:
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["user_id"] = 2
                sess["name"] = "Rate Limit Tester"
                sess["email"] = "ratelimit@example.com"
                sess["user_role"] = "customer"

            for endpoint in ("/api/create-order", "/api/verify-payment", "/place_order"):
                limiter.reset()
                statuses = [client.post(endpoint, json={}).status_code for _ in range(11)]
                assert 429 in statuses, f"Expected 429 on {endpoint}, got {statuses}"
    finally:
        try:
            limiter.reset()
        except Exception:
            pass
        limiter._storage_uri = orig_storage_uri
        limiter.enabled = orig_enabled


def test_short_and_weak_passwords_rejected():
    """Verify passwords shorter than 8 chars or missing a letter/digit are rejected."""
    from core.utils import validate_user_input

    ok_short, msg_short = validate_user_input("Alice", "alice@example.com", "Abc123")
    assert ok_short is False
    assert "8 characters" in (msg_short or "")

    ok_no_digit, msg_no_digit = validate_user_input("Alice", "alice@example.com", "OnlyLetters")
    assert ok_no_digit is False
    assert "letter and one digit" in (msg_no_digit or "")

    ok_no_letter, msg_no_letter = validate_user_input("Alice", "alice@example.com", "12345678")
    assert ok_no_letter is False
    assert "letter and one digit" in (msg_no_letter or "")

    ok_valid, msg_valid = validate_user_input("Alice", "alice@example.com", "Valid123")
    assert ok_valid is True
    assert msg_valid is None


def test_signature_mismatch_log_does_not_contain_signatures(caplog):
    """Verify signature mismatch logs omit both received and expected HMAC signatures."""
    import hashlib
    import hmac
    import logging
    from core.config import Config

    orig_secret = Config.RAZORPAY_KEY_SECRET
    orig_webhook_secret = Config.RAZORPAY_WEBHOOK_SECRET
    secret = "super_secret_razorpay_key_999"
    Config.RAZORPAY_KEY_SECRET = secret
    Config.RAZORPAY_WEBHOOK_SECRET = secret

    order_id = "order_log_test_123"
    payment_id = "pay_log_test_456"
    bad_sig = "bad_received_signature_abcdef1234567890"
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    raw_body = b'{"event":"payment.captured"}'
    expected_webhook_sig = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    try:
        with caplog.at_level(logging.WARNING, logger="services.payment_service"):
            assert PaymentService.verify_payment_signature(order_id, payment_id, bad_sig) is False
            assert PaymentService.verify_webhook_signature(raw_body, bad_sig) is False

        log_output = caplog.text
        assert order_id in log_output
        assert payment_id in log_output
        assert expected_sig not in log_output
        assert expected_webhook_sig not in log_output
        assert bad_sig not in log_output
        assert secret not in log_output
    finally:
        Config.RAZORPAY_KEY_SECRET = orig_secret
        Config.RAZORPAY_WEBHOOK_SECRET = orig_webhook_secret


def test_no_external_cdn_asset_urls_in_templates_or_js():
    """Verify templates/ and static/js/ load no external http(s):// assets other than Razorpay checkout."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    url_pattern = re.compile(r"https?://[^\s'\"<>)]+")
    allowed_prefixes = (
        "https://checkout.razorpay.com/",
        "http://www.w3.org/2000/svg",
    )
    ignored_nav_prefixes = (
        "https://wa.me/",
        "https://www.dailydrop.com",
    )

    violations = []
    for folder in (root / "templates", root / "static" / "js"):
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix not in {".html", ".js"}:
                continue
            rel = path.relative_to(root)
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                for match in url_pattern.findall(line):
                    if match.startswith(allowed_prefixes):
                        continue
                    if match.startswith(ignored_nav_prefixes) and "<a " in line:
                        continue
                    violations.append(f"{rel}:{lineno}: {match}")

    assert not violations, "Disallowed external asset URLs found:\n" + "\n".join(violations)

    # Also verify script-src only allows checkout.razorpay.com externally
    app = create_app("testing")
    with app.test_client() as client:
        csp = client.get("/healthz").headers.get("Content-Security-Policy", "")
    script_src = next((p.strip() for p in csp.split(";") if p.strip().startswith("script-src ")), "")
    external_script_hosts = [tok for tok in script_src.split()[1:] if tok.startswith(("http://", "https://"))]
    assert external_script_hosts == ["https://checkout.razorpay.com"]


def test_storefront_pages_render_csrf_meta_and_mutations_require_token():
    """Verify storefront/info pages emit csrf-token meta and wishlist/order mutations enforce it."""
    import re

    app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = True

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 2
            sess["name"] = "Demo Customer"
            sess["email"] = "demo_dailydrop@gmail.com"
            sess["user_role"] = "customer"

        tokens = {}
        for route in ("/index", "/wishlist", "/cart", "/orders", "/about_us", "/contact_us", "/faqs", "/grocery"):
            res = client.get(route)
            assert res.status_code == 200, f"Unexpected status {res.status_code} on {route}"
            html = res.get_data(as_text=True)
            match = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
            assert match is not None, f"Missing csrf-token meta tag on {route}"
            tokens[route] = match.group(1)

        # Wishlist toggle without CSRF fails 400; with token from /index succeeds 200
        assert client.post("/api/v1/wishlist/toggle", json={"product_id": 1}).status_code == 400
        res_toggle = client.post(
            "/api/v1/wishlist/toggle",
            json={"product_id": 1},
            headers={"X-CSRFToken": tokens["/index"]},
        )
        assert res_toggle.status_code == 200
        assert res_toggle.get_json()["success"] is True

        # Wishlist remove without CSRF fails 400; with token from /wishlist succeeds 200
        assert client.post("/api/v1/wishlist/remove", json={"product_id": 1}).status_code == 400
        res_remove = client.post(
            "/api/v1/wishlist/remove",
            json={"product_id": 1},
            headers={"X-CSRFToken": tokens["/wishlist"]},
        )
        assert res_remove.status_code == 200
        assert res_remove.get_json()["success"] is True

        # Cart order placement without CSRF fails 400; with token from /cart succeeds 200
        order_payload = {
            "full_name": "Demo Customer",
            "phone_number": "9876543210",
            "address": "123 CSRF Lane, Bangalore",
            "city": "Bangalore",
            "payment_method": "COD",
            "products": [{"id": 1, "product_id": 1, "quantity": 1}],
        }
        assert client.post("/place_order", json=order_payload).status_code == 400
        res_order = client.post(
            "/place_order",
            json=order_payload,
            headers={"X-CSRFToken": tokens["/cart"]},
        )
        assert res_order.status_code == 200
        assert res_order.get_json()["success"] is True
