from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ApprovalDecision(StrEnum):
    APPROVED = "approved"
    RETURNED = "returned"


class DocumentVersion(Base):
    __tablename__ = "document_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    protocol_id: Mapped[int] = mapped_column(ForeignKey("test_protocols.id"), index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    doc_type: Mapped[str] = mapped_column(String(50))  # protocol, methodology, report
    s3_key: Mapped[str] = mapped_column(String(512), unique=True)
    sha256_hash: Mapped[str] = mapped_column(String(64))

    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("document_versions.id"), nullable=True
    )
    evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("evidences.id"), nullable=True
    )
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decision: Mapped[str] = mapped_column(String(32))
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class Dossier(Base):
    __tablename__ = "dossiers"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    checklist_id: Mapped[int] = mapped_column(ForeignKey("checklists.id"), index=True)
    generated_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    coverage_percent: Mapped[float] = mapped_column(Float)  # Правило BR-6
    s3_key: Mapped[str] = mapped_column(String(512), unique=True)
    sha256_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class LLMReviewLog(Base):
    __tablename__ = "llm_review_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    protocol_id: Mapped[int] = mapped_column(ForeignKey("test_protocols.id"), index=True)
    checklist_id: Mapped[int] = mapped_column(ForeignKey("checklists.id"), index=True)
    requested_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))

    model_name: Mapped[str] = mapped_column(String(100), default="gemma3:4b")
    prompt_text: Mapped[str] = mapped_column(Text)
    response_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
