from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.models.user import UserRole


class AdminRoleUpdate(BaseModel):
    role: UserRole


class AdminStatusUpdate(BaseModel):
    is_active: bool


class AdminPasswordResetRequest(BaseModel):
    new_password: str = Field(..., min_length=6, max_length=128)


class AdminActionResponse(BaseModel):
    user_id: int
    email: str
    role: str
    is_active: bool
    message: str


class AdminStatsResponse(BaseModel):
    generated_at: datetime
    users_total: int
    users_active: int
    users_by_role: dict[str, int]
    products_total: int
    checklists_total: int
    requirements_total: int
    protocols_total: int
    protocols_by_status: dict[str, int]
    measurements_total: int
    measurements_signed: int
    measurements_out_of_limits: int
    evidences_total: int
    evidences_by_status: dict[str, int]
    evidences_total_bytes: int
    evidences_total_mb: float
    document_versions_total: int
    approvals_total: int
    dossiers_total: int
    llm_reviews_total: int
    s3_bucket: str
    ollama_model: str


class IntegrityItemResult(BaseModel):
    entity_type: Literal["evidence", "document_version", "dossier"]
    entity_id: int
    s3_key: str
    expected_sha256: str
    actual_sha256: str | None = None
    status: Literal["ok", "hash_mismatch", "missing_in_s3", "s3_error", "skipped_too_large"]
    detail: str | None = None


class IntegrityCheckResponse(BaseModel):
    checked_at: datetime
    scope: str
    total_scanned: int
    checked_ok: int
    hash_mismatch: int
    missing_in_s3: int
    s3_error: int
    skipped_too_large: int
    results: list[IntegrityItemResult]


class AdminLLMLogSummary(BaseModel):
    id: int
    protocol_id: int
    checklist_id: int
    requested_by_id: int
    model_name: str
    prompt_length: int
    response_length: int
    created_at: datetime
