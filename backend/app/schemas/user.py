from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.user import UserRole


class UserCreate(BaseModel):
    email: str = Field(..., max_length=255, examples=["engineer@proofbase.ua"])
    password: str = Field(..., min_length=6, max_length=128, examples=["secret123"])
    full_name: str = Field(..., min_length=2, max_length=255, examples=["Олександр Хохлов"])
    role: UserRole = Field(default=UserRole.ENGINEER)


class UserResponse(BaseModel):
    id: int
    email: str
    full_name: str
    role: str
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UserSelfUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=255)
    email: str | None = Field(default=None, min_length=3, max_length=255)


class UserDataExportResponse(BaseModel):
    exported_at: datetime
    user: UserResponse
    relations: dict[str, list[dict[str, Any]]]
    audit_log: list[dict[str, Any]]
