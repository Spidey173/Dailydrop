"""
Unit tests for tasks.send_order_confirmation_task (Task 8):
1. Sends an HTML confirmation email via mocked smtplib.SMTP using env-configured SMTP settings.
2. Enforces idempotency so a second invocation for the same order_id does not send twice.
3. Supports STARTTLS and SMTP authentication when configured.
4. Gracefully skips SMTP when recipient_email is missing or not an email address.
"""

from unittest.mock import MagicMock, patch

from tasks import send_order_confirmation_task


def test_send_order_confirmation_sends_html_email_and_is_idempotent(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "mailhog")
    monkeypatch.setenv("SMTP_PORT", "1025")
    monkeypatch.setenv("SMTP_FROM", "orders@dailydrop.local")
    monkeypatch.setenv("SMTP_USE_TLS", "false")
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)

    mock_server = MagicMock()
    mock_smtp_cm = MagicMock()
    mock_smtp_cm.__enter__.return_value = mock_server
    mock_smtp_cm.__exit__.return_value = False

    with patch("tasks.smtplib.SMTP", return_value=mock_smtp_cm) as mock_smtp_cls:
        res1 = send_order_confirmation_task(
            order_id=9001,
            recipient_name="Aarav Sharma",
            recipient_email="aarav@example.com",
            total_amount=349.50,
            payment_method="Razorpay",
        )
        assert res1["status"] == "delivered"
        assert res1["invoice_number"] == "INV-2026-009001"
        assert res1["recipient"] == "aarav@example.com"

        mock_smtp_cls.assert_called_once_with("mailhog", 1025, timeout=10.0)
        mock_server.starttls.assert_not_called()
        mock_server.login.assert_not_called()
        mock_server.send_message.assert_called_once()

        sent_msg = mock_server.send_message.call_args[0][0]
        assert sent_msg["To"] == "aarav@example.com"
        assert sent_msg["From"] == "orders@dailydrop.local"
        assert "#9001" in sent_msg["Subject"]
        assert "INV-2026-009001" in sent_msg["Subject"]
        html_part = sent_msg.get_body(preferencelist=("html",))
        assert html_part is not None
        html_content = html_part.get_content()
        assert "Aarav Sharma" in html_content
        assert "₹349.50" in html_content
        assert "Razorpay" in html_content

        # Second call for the same order_id must be idempotent (no second SMTP send)
        res2 = send_order_confirmation_task(
            order_id=9001,
            recipient_name="Aarav Sharma",
            recipient_email="aarav@example.com",
            total_amount=349.50,
            payment_method="Razorpay",
        )
        assert res2["status"] == "already_sent"
        assert mock_smtp_cls.call_count == 1
        assert mock_server.send_message.call_count == 1


def test_send_order_confirmation_supports_tls_and_auth(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USE_TLS", "true")
    monkeypatch.setenv("SMTP_USERNAME", "mailer")
    monkeypatch.setenv("SMTP_PASSWORD", "secret_pw")

    mock_server = MagicMock()
    mock_smtp_cm = MagicMock()
    mock_smtp_cm.__enter__.return_value = mock_server
    mock_smtp_cm.__exit__.return_value = False

    with patch("tasks.smtplib.SMTP", return_value=mock_smtp_cm) as mock_smtp_cls:
        res = send_order_confirmation_task(
            order_id=9002,
            recipient_name="Priya",
            recipient_email="priya@example.com",
            total_amount=120.0,
            payment_method="COD",
        )
        assert res["status"] == "delivered"
        mock_smtp_cls.assert_called_once_with("smtp.example.com", 587, timeout=10.0)
        mock_server.starttls.assert_called_once()
        mock_server.login.assert_called_once_with("mailer", "secret_pw")
        mock_server.send_message.assert_called_once()


def test_send_order_confirmation_skips_when_no_valid_email(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "mailhog")
    with patch("tasks.smtplib.SMTP") as mock_smtp_cls:
        res = send_order_confirmation_task(
            order_id=9003,
            recipient_name="Phone Only",
            recipient_email="9876543210",
            total_amount=80.0,
        )
        assert res["status"] == "skipped_no_email"
        mock_smtp_cls.assert_not_called()
