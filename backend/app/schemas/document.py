from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.document import ApprovalDecision


class DocType(StrEnum):
    PROTOCOL = "protocol"
    METHODOLOGY = "methodology"
    REPORT = "report"


class DocumentVersionResponse(BaseModel):
    id: int
    protocol_id: int
    version_number: int
    doc_type: str
    s3_key: str
    sha256_hash: str
    author_id: int
    status: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ApprovalCreate(BaseModel):
    document_version_id: int | None = Field(default=None, examples=[None])
    evidence_id: int | None = Field(default=None, examples=[1])
    reviewer_id: int = Field(..., examples=[2])
    decision: ApprovalDecision
    comment: str | None = Field(
        default=None, examples=["Фото відповідає вимозі REQ-01"]
    )

    @model_validator(mode="after")
    def check_target(self) -> "ApprovalCreate":
        if (self.document_version_id is not None) == (self.evidence_id is not None):
            raise ValueError(
                "Вкажіть рівно одне поле: document_version_id або evidence_id"
            )
        return self


class ApprovalResponse(BaseModel):
    id: int
    document_version_id: int | None
    evidence_id: int | None
    reviewer_id: int
    decision: str
    comment: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CoverageRequirementItem(BaseModel):
    requirement_id: int
    code: str
    title: str
    is_mandatory: bool
    is_covered: bool
    approved_evidences: int
    pending_evidences: int
    rejected_evidences: int


class ProtocolCoverageResponse(BaseModel):
    protocol_id: int
    product_id: int
    checklist_id: int
    total_requirements: int
    mandatory_requirements: int
    approved_mandatory: int
    approved_total: int
    with_pending_evidence: int
    coverage_percent: float
    total_coverage_percent: float
    missing_mandatory_codes: list[str]
    requirements: list[CoverageRequirementItem]
