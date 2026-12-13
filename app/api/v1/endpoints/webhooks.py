"""Razorpay webhook endpoint (CSRF-exempt, raw-body HMAC-SHA256 verified)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.schemas.payment import WebhookAckResponse
from app.services.webhook_service import WebhookService

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


@router.post(
    "/razorpay",
    response_model=WebhookAckResponse,
    status_code=status.HTTP_200_OK,
    summary="Receive and verify Razorpay payment webhooks",
)
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str = Header(default="", alias="X-Razorpay-Signature"),
    db: AsyncSession = Depends(get_db),
) -> WebhookAckResponse:
    raw_body = await request.body()
    service = WebhookService(db)
    result = await service.process_razorpay_webhook(
        raw_body=raw_body,
        signature=x_razorpay_signature,
    )
    return WebhookAckResponse(**result)
