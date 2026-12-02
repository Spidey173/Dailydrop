"""
Asynchronous Worker Tasks for Daily Drop.

Executed by the background worker process (RQ) to decouple
post-checkout side-effects from the user-facing HTTP request thread.
"""

from email.message import EmailMessage
import html
import logging
import os
import smtplib
import time
from typing import Any, Dict, List, Optional

import psycopg2
from redis.exceptions import RedisError

logger = logging.getLogger("dailydrop.worker")

CONFIRMATION_EMAIL_TTL_SECONDS = 30 * 24 * 3600  # 30 days
CONFIRMATION_LOCK_TTL_SECONDS = 120


def _build_order_confirmation_email(
    order_id: int,
    invoice_number: str,
    recipient_name: str,
    recipient_email: str,
    total_amount: float,
    payment_method: str,
    sender_email: str,
) -> EmailMessage:
    """Build a multipart plain-text + HTML order confirmation email."""
    safe_name = html.escape(recipient_name or "Customer")
    safe_method = html.escape(payment_method or "COD")
    formatted_total = f"₹{float(total_amount):.2f}"

    msg = EmailMessage()
    msg["Subject"] = f"DailyDrop Order Confirmed — #{order_id} ({invoice_number})"
    msg["From"] = sender_email
    msg["To"] = recipient_email

    plain_body = (
        f"Hi {recipient_name or 'Customer'},\n\n"
        f"Thank you for shopping with DailyDrop! Your order #{order_id} is confirmed.\n"
        f"Invoice: {invoice_number}\n"
        f"Total Paid: {formatted_total}\n"
        f"Payment Method: {payment_method}\n\n"
        f"Your essentials are being packed and will be on their way shortly.\n"
        f"— DailyDrop Team"
    )
    html_body = f"""<!DOCTYPE html>
<html lang="en">
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; color: #111827; background: #f9fafb; padding: 24px;">
  <div style="max-width: 560px; margin: 0 auto; background: #ffffff; border-radius: 12px; padding: 24px; border: 1px solid #e5e7eb;">
    <h2 style="margin-top: 0; color: #059669;">DailyDrop Order Confirmed</h2>
    <p>Hi <strong>{safe_name}</strong>,</p>
    <p>Thank you for your order! Here is your confirmation summary:</p>
    <table style="width: 100%; border-collapse: collapse; margin: 16px 0;">
      <tr><td style="padding: 8px 0; color: #6b7280;">Order ID</td><td style="padding: 8px 0; font-weight: 700; text-align: right;">#{order_id}</td></tr>
      <tr><td style="padding: 8px 0; color: #6b7280;">Invoice</td><td style="padding: 8px 0; font-weight: 700; text-align: right;">{html.escape(invoice_number)}</td></tr>
      <tr><td style="padding: 8px 0; color: #6b7280;">Payment Method</td><td style="padding: 8px 0; text-align: right;">{safe_method}</td></tr>
      <tr><td style="padding: 8px 0; color: #6b7280; border-top: 1px solid #e5e7eb;">Total Amount</td><td style="padding: 8px 0; font-weight: 800; color: #059669; text-align: right; border-top: 1px solid #e5e7eb;">{formatted_total}</td></tr>
    </table>
    <p style="color: #4b5563; font-size: 14px;">Your order is being packed at your nearest dark store.</p>
  </div>
</body>
</html>"""

    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")
    return msg


def send_order_confirmation_task(
    order_id: int, recipient_name: str, recipient_email: Optional[str], total_amount: float, payment_method: str = "COD"
) -> Dict[str, Any]:
    """
    Background Task: Send an idempotent HTML order confirmation email via env-configured SMTP
    (e.g., MailHog on smtp://mailhog:1025 in Docker Compose).
    """
    from services.redis_service import RedisService

    invoice_number = f"INV-2026-{order_id:06d}"
    sent_key = f"email:order_confirmation:sent:{order_id}"
    lock_key = f"email:order_confirmation:lock:{order_id}"

    redis_client = RedisService.get_client()
    lock_acquired = False
    if redis_client is not None:
        try:
            if redis_client.get(sent_key):
                logger.info(
                    f"[Worker] Order confirmation already sent for Order #{order_id} ({invoice_number}); skipping duplicate."
                )
                return {
                    "status": "already_sent",
                    "order_id": order_id,
                    "invoice_number": invoice_number,
                    "recipient": recipient_email or recipient_name,
                    "processed_at": time.time(),
                }
            lock_acquired = bool(redis_client.set(lock_key, invoice_number, nx=True, ex=CONFIRMATION_LOCK_TTL_SECONDS))
            if not lock_acquired:
                logger.info(f"[Worker] Order confirmation already in progress for Order #{order_id}; skipping.")
                return {
                    "status": "already_sent",
                    "order_id": order_id,
                    "invoice_number": invoice_number,
                    "recipient": recipient_email or recipient_name,
                    "processed_at": time.time(),
                }
        except RedisError as exc:
            logger.warning(f"[Worker] Redis idempotency check unavailable for Order #{order_id}: {exc}")

    try:
        logger.info(
            f"[Worker] Processing order confirmation for Order #{order_id} to {recipient_name} "
            f"({recipient_email or 'phone'}). Amount: ₹{total_amount:.2f}"
        )

        if not recipient_email or "@" not in str(recipient_email):
            logger.info(
                f"[Worker] No valid email address for Order #{order_id} ({recipient_email}); skipping SMTP send."
            )
            return {
                "status": "skipped_no_email",
                "order_id": order_id,
                "invoice_number": invoice_number,
                "recipient": recipient_email or recipient_name,
                "processed_at": time.time(),
            }

        smtp_host = os.getenv("SMTP_HOST", "").strip()
        smtp_port = int(os.getenv("SMTP_PORT", "1025"))
        smtp_from = os.getenv("SMTP_FROM", "orders@dailydrop.local").strip() or "orders@dailydrop.local"
        smtp_user = os.getenv("SMTP_USERNAME", "").strip()
        smtp_pass = os.getenv("SMTP_PASSWORD", "")
        smtp_use_tls = os.getenv("SMTP_USE_TLS", "false").strip().lower() in ("true", "1", "yes")
        smtp_timeout = float(os.getenv("SMTP_TIMEOUT", "10"))

        msg = _build_order_confirmation_email(
            order_id=order_id,
            invoice_number=invoice_number,
            recipient_name=recipient_name,
            recipient_email=str(recipient_email),
            total_amount=total_amount,
            payment_method=payment_method,
            sender_email=smtp_from,
        )

        if smtp_host:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=smtp_timeout) as server:
                if smtp_use_tls:
                    server.starttls()
                if smtp_user:
                    server.login(smtp_user, smtp_pass)
                server.send_message(msg)
            logger.info(
                f"[Worker] Sent HTML confirmation email ({invoice_number}) for Order #{order_id} "
                f"to {recipient_email} via {smtp_host}:{smtp_port}"
            )
        else:
            logger.info(
                f"[Worker] SMTP_HOST not configured; logged receipt {invoice_number} for Order #{order_id} "
                f"({recipient_email}) without network dispatch."
            )

        if redis_client is not None:
            try:
                redis_client.set(sent_key, invoice_number, ex=CONFIRMATION_EMAIL_TTL_SECONDS)
            except RedisError as exc:
                logger.warning(f"[Worker] Failed to persist sent idempotency key for Order #{order_id}: {exc}")

        return {
            "status": "delivered",
            "order_id": order_id,
            "invoice_number": invoice_number,
            "recipient": recipient_email,
            "processed_at": time.time(),
        }
    finally:
        if redis_client is not None and lock_acquired:
            try:
                redis_client.delete(lock_key)
            except RedisError:
                pass


def check_low_stock_alerts_task(product_ids: List[int]) -> List[Dict[str, Any]]:
    """
    Background Task: Inspect stock counts for purchased products and dispatch low-stock alerts to admin.
    """
    if not product_ids:
        return []

    from core.database import DatabaseError, get_db_connection
    from psycopg2.extras import RealDictCursor

    alerts = []
    try:
        with get_db_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                format_strings = ",".join(["%s"] * len(product_ids))
                cursor.execute(
                    f"SELECT product_id, name, stock FROM products WHERE product_id IN ({format_strings})",
                    tuple(product_ids),
                )
                rows = cursor.fetchall()
                for row in rows:
                    p = dict(row)
                    stock = p.get("stock", 0)
                    if stock <= 10:
                        logger.warning(
                            f"[Worker Alert] ⚠️ LOW STOCK WARNING: Product '{p.get('name')}' (#{p.get('product_id')}) has only {stock} units left!"
                        )
                        alerts.append(
                            {
                                "product_id": p.get("product_id"),
                                "name": p.get("name"),
                                "stock": stock,
                                "severity": "CRITICAL" if stock < 5 else "WARNING",
                            }
                        )
    except (psycopg2.Error, DatabaseError) as e:
        logger.error(f"[Worker] Error checking low stock in background: {e}", exc_info=True)
    except Exception:
        logger.exception("[Worker] Unexpected error checking low stock in background")
        raise

    return alerts
