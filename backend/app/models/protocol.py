from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ProtocolStatus(StrEnum):
    DRAFT = "draft"              
    IN_PROGRESS = "in_progress"  
    IN_REVIEW = "in_review"      
    APPROVED = "approved"        
    RETURNED = "returned"        
    ARCHIVED = "archived"        


class EvidenceStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class TestProtocol(Base):
    __tablename__ = "test_protocols"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    checklist_id: Mapped[int] = mapped_column(ForeignKey("checklists.id"), index=True)
    executor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))

    title: Mapped[str] = mapped_column(String(255))
    conditions: Mapped[str | None] = mapped_column(Text, nullable=True)

    min_temp_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_temp_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_current_a: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_current_a: Mapped[float | None] = mapped_column(Float, nullable=True)

    status: Mapped[str] = mapped_column(String(32), default=ProtocolStatus.DRAFT)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

    measurements: Mapped[list["Measurement"]] = relationship(back_populates="protocol")
    evidences: Mapped[list["Evidence"]] = relationship(back_populates="protocol")


class Measurement(Base):
    __tablename__ = "measurements"

    id: Mapped[int] = mapped_column(primary_key=True)
    protocol_id: Mapped[int] = mapped_column(ForeignKey("test_protocols.id"), index=True)
    device_id: Mapped[str] = mapped_column(String(100), index=True)  # ID плати ESP32

    temperature_c: Mapped[float] = mapped_column(Float)
    current_a: Mapped[float] = mapped_column(Float)
    is_within_limits: Mapped[bool] = mapped_column(Boolean, default=True)

    is_signed: Mapped[bool] = mapped_column(Boolean, default=False)
    signed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    signed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    measured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )

    protocol: Mapped["TestProtocol"] = relationship(back_populates="measurements")


class Evidence(Base):
    __tablename__ = "evidences"

    id: Mapped[int] = mapped_column(primary_key=True)

    client_uuid: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    protocol_id: Mapped[int] = mapped_column(ForeignKey("test_protocols.id"), index=True)
    requirement_id: Mapped[int] = mapped_column(
        ForeignKey("requirements.id"), index=True
    )

    replaces_evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("evidences.id"), nullable=True
    )

    file_name: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(100))
    file_size: Mapped[int] = mapped_column(Integer)
    s3_key: Mapped[str] = mapped_column(String(512), unique=True)
    sha256_hash: Mapped[str] = mapped_column(String(64), index=True)

    status: Mapped[str] = mapped_column(String(32), default=EvidenceStatus.PENDING)
    uploaded_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )

    protocol: Mapped["TestProtocol"] = relationship(back_populates="evidences")
