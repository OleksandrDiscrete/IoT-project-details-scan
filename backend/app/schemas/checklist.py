from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class RequirementCreate(BaseModel):
    code: str = Field(..., max_length=50, examples=["REQ-01"])
    title: str = Field(..., max_length=255, examples=["Перевірка струму спокою"])
    description: str | None = Field(default=None, examples=["Струм не перевищує 0.5 А при 12 В"])
    is_mandatory: bool = Field(default=True)


class RequirementResponse(BaseModel):
    id: int
    code: str
    title: str
    description: str | None
    is_mandatory: bool

    model_config = ConfigDict(from_attributes=True)


class ChecklistCreate(BaseModel):
    title: str = Field(..., max_length=255, examples=["Навчальний аудит блоку живлення"])
    description: str | None = Field(default=None)
    created_by_id: int = Field(..., examples=[1])
    requirements: list[RequirementCreate] = Field(default_factory=list)


class ChecklistResponse(BaseModel):
    id: int
    title: str
    description: str | None
    created_by_id: int
    created_at: datetime
    requirements: list[RequirementResponse]

    model_config = ConfigDict(from_attributes=True)
