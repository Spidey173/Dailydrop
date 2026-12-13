"""Async SQLAlchemy 2.0 repository for ContactMessages."""

from __future__ import annotations

from typing import List

from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.contact import ContactMessage


class ContactRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        name: str,
        email: str,
        message: str,
        subject: str = "General Inquiry",
        phone: str | None = None,
        user_id: int | None = None,
    ) -> ContactMessage:
        record = ContactMessage(
            user_id=user_id,
            name=name.strip(),
            email=email.strip().lower(),
            phone=phone,
            subject=(subject or "General Inquiry").strip(),
            message=message.strip(),
        )
        self.session.add(record)
        await self.session.flush()
        await self.session.refresh(record)
        return record

    async def list_all(self) -> List[ContactMessage]:
        result = await self.session.execute(
            select(ContactMessage).order_by(desc(ContactMessage.timestamp), desc(ContactMessage.id))
        )
        return list(result.scalars().all())

    async def delete_by_id(self, message_id: int) -> bool:
        result = await self.session.execute(
            delete(ContactMessage).where(ContactMessage.id == message_id)
        )
        await self.session.flush()
        return (int(getattr(result, "rowcount", 0) or 0) or 0) > 0
