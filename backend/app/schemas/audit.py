from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DossierCreate(BaseModel):
    protocol_id: int = Field(..., examples=[1])
    generated_by_id: int = Field(..., examples=[1])
    include_files: bool = Field(
        default=False,
        description="Чи пакувати самі файли доказів із S3 всередину ZIP-архіву",
    )


class DossierResponse(BaseModel):
    id: int
    product_id: int
    checklist_id: int
    generated_by_id: int
    coverage_percent: float
    s3_key: str
    sha256_hash: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LLMReviewRequest(BaseModel):
    protocol_id: int = Field(..., examples=[1])
    requested_by_id: int = Field(..., examples=[1])


class LLMReviewResponse(BaseModel):
    id: int
    protocol_id: int
    checklist_id: int
    requested_by_id: int
    model_name: str
    prompt_text: str
    response_json: str
    parsed_response: dict[str, Any]
    created_at: datetime
