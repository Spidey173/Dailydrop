"""Public contact inquiry endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies.rate_limit import rate_limit
from app.schemas.contact import ContactCreateRequest, ContactMessageResponse
from app.services.contact_service import ContactService

router = APIRouter(prefix="/contact", tags=["Contact"])


@router.post(
    "",
    response_model=ContactMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a customer support or feedback inquiry",
    dependencies=[Depends(rate_limit(10, 60, "contact_submit"))],
)
async def create_contact_message(
    payload: ContactCreateRequest,
    db: AsyncSession = Depends(get_db),
) -> ContactMessageResponse:
    service = ContactService(db)
    record = await service.submit_inquiry(
        name=payload.name,
        email=str(payload.email),
        message=payload.message,
        phone=payload.phone,
        subject=payload.subject,
    )
    return ContactMessageResponse.model_validate(record)
