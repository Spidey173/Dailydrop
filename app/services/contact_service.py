"""Customer Contact / Inquiry Service."""

from __future__ import annotations

from typing import List

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models.contact import ContactMessage
from app.repositories.contact_repo import ContactRepository


class ContactService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = ContactRepository(session)

    async def submit_inquiry(
        self,
        *,
        name: str,
        email: str,
        message: str,
        phone: str | None = None,
        subject: str = "General Inquiry",
        user_id: int | None = None,
    ) -> ContactMessage:
        return await self.repo.create(
            name=name,
            email=email,
            message=message,
            phone=phone,
            subject=subject,
            user_id=user_id,
        )

    async def list_inquiries(self) -> List[ContactMessage]:
        return await self.repo.list_all()

    async def delete_inquiry(self, message_id: int) -> None:
        deleted = await self.repo.delete_by_id(message_id)
        if not deleted:
            raise NotFoundError(f"Inquiry {message_id} not found.", code="INQUIRY_NOT_FOUND")
