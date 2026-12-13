"""Contact / customer inquiry Pydantic v2 schemas."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator


class ContactCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: EmailStr
    phone: Optional[str] = Field(default=None, max_length=50)
    subject: str = Field(default="General Inquiry", max_length=255)
    message: str = Field(..., min_length=5, max_length=2000)

    @field_validator("name", "message", "subject")
    @classmethod
    def strip_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be empty.")
        return cleaned


class ContactMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: Optional[int] = None
    name: str
    email: str
    phone: Optional[str] = None
    subject: str = "General Inquiry"
    message: str
    timestamp: Optional[datetime] = None
    created_at: Optional[datetime] = None

    @model_validator(mode="after")
    def _sync_timestamps(self) -> "ContactMessageResponse":
        if self.created_at is None and self.timestamp is not None:
            self.created_at = self.timestamp
        elif self.timestamp is None and self.created_at is not None:
            self.timestamp = self.created_at
        return self


class ContactListResponse(BaseModel):
    success: bool = True
    messages: List[ContactMessageResponse]
    count: int
