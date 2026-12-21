from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.protocol import ProtocolStatus


class ProtocolCreate(BaseModel):
    product_id: int = Field(..., examples=[1])
    checklist_id: int = Field(..., examples=[1])
    executor_id: int = Field(..., examples=[1])
    title: str = Field(
        ...,
        min_length=2,
        max_length=255,
        examples=["Тест блока живлення під навантаженням"],
    )
    conditions: str | None = Field(
        default=None,
        examples=["Кімнатна температура 22 °C, живлення 12 В DC"],
    )
    min_temp_c: float | None = Field(default=None, examples=[15.0])
    max_temp_c: float | None = Field(default=None, examples=[65.0])
    min_current_a: float | None = Field(default=None, examples=[0.1])
    max_current_a: float | None = Field(default=None, examples=[2.0])

    @model_validator(mode="after")
    def validate_limits(self) -> "ProtocolCreate":
        if (
            self.min_temp_c is not None
            and self.max_temp_c is not None
            and self.min_temp_c > self.max_temp_c
        ):
            raise ValueError("min_temp_c не може бути більшою за max_temp_c")
        if (
            self.min_current_a is not None
            and self.max_current_a is not None
            and self.min_current_a > self.max_current_a
        ):
            raise ValueError("min_current_a не може бути більшим за max_current_a")
        return self


class ProtocolStatusUpdate(BaseModel):
    status: ProtocolStatus


class ProtocolResponse(BaseModel):
    id: int
    product_id: int
    checklist_id: int
    executor_id: int
    title: str
    conditions: str | None
    min_temp_c: float | None
    max_temp_c: float | None
    min_current_a: float | None
    max_current_a: float | None
    status: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MeasurementCreate(BaseModel):
    device_id: str = Field(
        ..., min_length=1, max_length=100, examples=["ESP32-BENCH-01"]
    )
    temperature_c: float = Field(..., examples=[42.5])
    current_a: float = Field(..., examples=[1.15])
    is_signed: bool = Field(default=False)
    signed_by_id: int | None = Field(default=None)
    measured_at: datetime | None = Field(default=None)


class MeasurementUpdate(BaseModel):
    temperature_c: float | None = Field(default=None, examples=[43.0])
    current_a: float | None = Field(default=None, examples=[1.2])


class MeasurementSignRequest(BaseModel):
    signed_by_id: int = Field(..., examples=[1])


class MeasurementResponse(BaseModel):
    id: int
    protocol_id: int
    device_id: str
    temperature_c: float
    current_a: float
    is_within_limits: bool
    is_signed: bool
    signed_by_id: int | None
    signed_at: datetime | None
    measured_at: datetime

    model_config = ConfigDict(from_attributes=True)
