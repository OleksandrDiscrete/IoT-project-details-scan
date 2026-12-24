from datetime import datetime, timezone
from enum import Enum
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.core.security import hash_password
from app.models.audit_log import AuditLog
from app.models.document import Approval, DocumentVersion, Dossier, LLMReviewLog
from app.models.product import Checklist
from app.models.protocol import Evidence, Measurement, TestProtocol
from app.models.user import User, UserRole
from app.schemas.user import (
    UserCreate,
    UserDataExportResponse,
    UserResponse,
    UserSelfUpdate,
)
from app.services.audit_log import log_action

router = APIRouter(prefix="/users", tags=["Users"])


def _as_str(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


@router.post("/", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreate,
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    existing = await db.execute(select(User).where(User.email == payload.email))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Користувач із такою електронною поштою вже існує",
        )

    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
        role=payload.role,
    )
    db.add(user)
    await db.flush()
    await log_action(
        db,
        user_id=current_admin.id,
        action="user.create",
        entity="user",
        entity_id=user.id,
        details={"role": _as_str(user.role)},
    )
    await db.commit()
    await db.refresh(user)
    return user


@router.get("/", response_model=list[UserResponse])
async def list_users(
    _: User = Depends(require_roles(UserRole.MANAGER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(User).order_by(User.id))
    return result.scalars().all()


@router.get("/me/data", response_model=UserDataExportResponse)
async def export_my_personal_data(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    uid = current_user.id

    checklists = (
        await db.execute(select(Checklist).where(Checklist.created_by_id == uid))
    ).scalars().all()
    protocols = (
        await db.execute(select(TestProtocol).where(TestProtocol.executor_id == uid))
    ).scalars().all()
    measurements = (
        await db.execute(select(Measurement).where(Measurement.signed_by_id == uid))
    ).scalars().all()
    evidences = (
        await db.execute(select(Evidence).where(Evidence.uploaded_by_id == uid))
    ).scalars().all()
    doc_versions = (
        await db.execute(select(DocumentVersion).where(DocumentVersion.author_id == uid))
    ).scalars().all()
    approvals = (
        await db.execute(select(Approval).where(Approval.reviewer_id == uid))
    ).scalars().all()
    dossiers = (
        await db.execute(select(Dossier).where(Dossier.generated_by_id == uid))
    ).scalars().all()
    llm_reviews = (
        await db.execute(select(LLMReviewLog).where(LLMReviewLog.requested_by_id == uid))
    ).scalars().all()
    audit_entries = (
        await db.execute(
            select(AuditLog)
            .where(
                or_(
                    AuditLog.user_id == uid,
                    (AuditLog.entity == "user") & (AuditLog.entity_id == uid),
                )
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        )
    ).scalars().all()

    response_data = UserDataExportResponse(
        exported_at=datetime.now(timezone.utc),
        user=UserResponse.model_validate(current_user),
        relations={
            "checklists": [
                {"id": c.id, "title": c.title, "created_at": c.created_at.isoformat()}
                for c in checklists
            ],
            "protocols": [
                {
                    "id": p.id,
                    "title": p.title,
                    "status": _as_str(p.status),
                    "created_at": p.created_at.isoformat(),
                }
                for p in protocols
            ],
            "signed_measurements": [
                {
                    "id": m.id,
                    "protocol_id": m.protocol_id,
                    "signed_at": m.signed_at.isoformat() if m.signed_at else None,
                }
                for m in measurements
            ],
            "evidences": [
                {
                    "id": e.id,
                    "protocol_id": e.protocol_id,
                    "file_name": e.file_name,
                    "status": _as_str(e.status),
                    "uploaded_at": e.uploaded_at.isoformat(),
                }
                for e in evidences
            ],
            "document_versions": [
                {
                    "id": d.id,
                    "protocol_id": d.protocol_id,
                    "doc_type": _as_str(d.doc_type),
                    "version_number": d.version_number,
                    "status": _as_str(d.status),
                    "created_at": d.created_at.isoformat(),
                }
                for d in doc_versions
            ],
            "approvals": [
                {
                    "id": a.id,
                    "document_version_id": a.document_version_id,
                    "evidence_id": a.evidence_id,
                    "decision": _as_str(a.decision),
                    "created_at": a.created_at.isoformat(),
                }
                for a in approvals
            ],
            "dossiers": [
                {
                    "id": d.id,
                    "product_id": d.product_id,
                    "coverage_percent": d.coverage_percent,
                    "created_at": d.created_at.isoformat(),
                }
                for d in dossiers
            ],
            "llm_reviews": [
                {
                    "id": r.id,
                    "protocol_id": r.protocol_id,
                    "model_name": r.model_name,
                    "created_at": r.created_at.isoformat(),
                }
                for r in llm_reviews
            ],
        },
        audit_log=[
            {
                "id": entry.id,
                "action": entry.action,
                "entity": entry.entity,
                "entity_id": entry.entity_id,
                "details": entry.details,
                "created_at": entry.created_at.isoformat(),
            }
            for entry in audit_entries
        ],
    )

    await log_action(
        db,
        user_id=uid,
        action="user.data_export",
        entity="user",
        entity_id=uid,
    )
    await db.commit()
    return response_data


@router.patch("/me", response_model=UserResponse)
async def update_my_profile(
    payload: UserSelfUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    changed_fields: list[str] = []

    if payload.email is not None:
        new_email = payload.email.strip()
        if new_email != current_user.email:
            if len(new_email) < 3 or "@" not in new_email:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Некоректний формат електронної пошти",
                )
            if new_email.endswith("@deleted.invalid"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Цей домен зарезервовано для знеособлених записів",
                )
            exists = await db.execute(
                select(User).where(User.email == new_email, User.id != current_user.id)
            )
            if exists.scalar_one_or_none():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Користувач із такою електронною поштою вже існує",
                )
            current_user.email = new_email
            changed_fields.append("email")

    if payload.full_name is not None:
        new_full_name = payload.full_name.strip()
        if len(new_full_name) < 2:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Повне ім'я має містити щонайменше 2 символи",
            )
        if new_full_name != current_user.full_name:
            current_user.full_name = new_full_name
            changed_fields.append("full_name")

    if changed_fields:
        await log_action(
            db,
            user_id=current_user.id,
            action="user.self_update",
            entity="user",
            entity_id=current_user.id,
            details={"changed_fields": changed_fields},
        )
        await db.commit()
        await db.refresh(current_user)

    return current_user
