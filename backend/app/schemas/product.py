from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class ProductCreate(BaseModel):
    serial_number: str = Field(..., min_length=1, max_length=100, examples=["SN-2026-001"])
    name: str = Field(..., min_length=1, max_length=255, examples=["Контролер живлення rev.B"])
    qr_code: str = Field(..., min_length=1, max_length=255, examples=["QR-PB-0001"])
    description: str | None = Field(default=None, examples=["Дослідний зразок для випробувань"])


class ProductResponse(BaseModel):
    id: int
    serial_number: str
    name: str
    qr_code: str
    description: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
