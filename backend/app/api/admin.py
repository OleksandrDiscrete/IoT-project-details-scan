import asyncio
import io
import json
import zipfile
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import require_roles
from app.core.security import hash_password
from app.models.document import Approval, DocumentVersion, Dossier, LLMReviewLog
from app.models.product import Checklist, Product, Requirement
from app.models.protocol import Evidence, Measurement, TestProtocol
from app.models.user import User, UserRole
from app.schemas.admin import (
    AdminActionResponse,
    AdminLLMLogSummary,
    AdminPasswordResetRequest,
    AdminRoleUpdate,
    AdminStatsResponse,
    AdminStatusUpdate,
    IntegrityCheckResponse,
    IntegrityItemResult,
)
from app.schemas.user import UserResponse
from app.services.storage import storage_service

router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(require_roles(UserRole.ADMIN))],
)


def _as_str(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


async def _count_other_active_admins(db: AsyncSession, exclude_user_id: int) -> int:
    result = await db.execute(
        select(func.count(User.id)).where(
            User.id != exclude_user_id,
            User.role == UserRole.ADMIN,
            User.is_active.is_(True),
        )
    )
    return result.scalar_one()


async def _group_counts(db: AsyncSession, column: Any) -> dict[str, int]:
    result = await db.execute(select(column, func.count()).group_by(column))
    return {_as_str(key): count for key, count in result.all()}


@router.get("/users", response_model=list[UserResponse])
async def list_admin_users(
    role: UserRole | None = None,
    is_active: bool | None = None,
    search: str | None = Query(default=None, min_length=1, max_length=100),
    db: AsyncSession = Depends(get_db),
):
    query = select(User).order_by(User.id)
    if role is not None:
        query = query.where(User.role == role)
    if is_active is not None:
        query = query.where(User.is_active.is_(is_active))
    if search is not None:
        pattern = f"%{search.strip()}%"
        query = query.where(
            or_(User.email.ilike(pattern), User.full_name.ilike(pattern))
        )
    result = await db.execute(query)
    return result.scalars().all()


@router.patch("/users/{user_id}/role", response_model=AdminActionResponse)
async def update_user_role(
    user_id: int,
    payload: AdminRoleUpdate,
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача не знайдено",
        )

    if _as_str(user.role) == UserRole.ADMIN.value and payload.role != UserRole.ADMIN:
        if user.id == current_admin.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Адміністратор не може зняти роль admin із власного облікового запису",
            )
        if user.is_active and await _count_other_active_admins(db, user.id) == 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Неможливо забрати роль в останнього активного адміністратора",
            )

    user.role = payload.role
    await db.commit()
    await db.refresh(user)
    return AdminActionResponse(
        user_id=user.id,
        email=user.email,
        role=_as_str(user.role),
        is_active=user.is_active,
        message=f"Роль користувача оновлено на '{_as_str(user.role)}'",
    )


@router.patch("/users/{user_id}/status", response_model=AdminActionResponse)
async def update_user_status(
    user_id: int,
    payload: AdminStatusUpdate,
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача не знайдено",
        )

    if not payload.is_active:
        if user.id == current_admin.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Адміністратор не може деактивувати власний обліковий запис",
            )
        if (
            _as_str(user.role) == UserRole.ADMIN.value
            and user.is_active
            and await _count_other_active_admins(db, user.id) == 0
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Неможливо деактивувати останнього активного адміністратора",
            )

    user.is_active = payload.is_active
    await db.commit()
    await db.refresh(user)
    state_text = "активовано" if user.is_active else "деактивовано"
    return AdminActionResponse(
        user_id=user.id,
        email=user.email,
        role=_as_str(user.role),
        is_active=user.is_active,
        message=f"Обліковий запис {state_text}",
    )


@router.post("/users/{user_id}/reset-password", response_model=AdminActionResponse)
async def reset_user_password(
    user_id: int,
    payload: AdminPasswordResetRequest,
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача не знайдено",
        )

    user.hashed_password = hash_password(payload.new_password)
    await db.commit()
    await db.refresh(user)
    return AdminActionResponse(
        user_id=user.id,
        email=user.email,
        role=_as_str(user.role),
        is_active=user.is_active,
        message="Пароль користувача успішно скинуто",
    )


@router.get("/stats", response_model=AdminStatsResponse)
async def get_system_stats(db: AsyncSession = Depends(get_db)):
    users_total = (await db.execute(select(func.count(User.id)))).scalar_one()
    users_active = (
        await db.execute(select(func.count(User.id)).where(User.is_active.is_(True)))
    ).scalar_one()
    products_total = (await db.execute(select(func.count(Product.id)))).scalar_one()
    checklists_total = (await db.execute(select(func.count(Checklist.id)))).scalar_one()
    requirements_total = (
        await db.execute(select(func.count(Requirement.id)))
    ).scalar_one()
    protocols_total = (
        await db.execute(select(func.count(TestProtocol.id)))
    ).scalar_one()
    measurements_total = (
        await db.execute(select(func.count(Measurement.id)))
    ).scalar_one()
    measurements_signed = (
        await db.execute(
            select(func.count(Measurement.id)).where(Measurement.is_signed.is_(True))
        )
    ).scalar_one()
    measurements_out_of_limits = (
        await db.execute(
            select(func.count(Measurement.id)).where(
                Measurement.is_within_limits.is_(False)
            )
        )
    ).scalar_one()
    evidences_total = (await db.execute(select(func.count(Evidence.id)))).scalar_one()
    evidences_total_bytes = (
        await db.execute(select(func.coalesce(func.sum(Evidence.file_size), 0)))
    ).scalar_one()
    document_versions_total = (
        await db.execute(select(func.count(DocumentVersion.id)))
    ).scalar_one()
    approvals_total = (await db.execute(select(func.count(Approval.id)))).scalar_one()
    dossiers_total = (await db.execute(select(func.count(Dossier.id)))).scalar_one()
    llm_reviews_total = (
        await db.execute(select(func.count(LLMReviewLog.id)))
    ).scalar_one()

    return AdminStatsResponse(
        generated_at=datetime.now(timezone.utc),
        users_total=users_total,
        users_active=users_active,
        users_by_role=await _group_counts(db, User.role),
        products_total=products_total,
        checklists_total=checklists_total,
        requirements_total=requirements_total,
        protocols_total=protocols_total,
        protocols_by_status=await _group_counts(db, TestProtocol.status),
        measurements_total=measurements_total,
        measurements_signed=measurements_signed,
        measurements_out_of_limits=measurements_out_of_limits,
        evidences_total=evidences_total,
        evidences_by_status=await _group_counts(db, Evidence.status),
        evidences_total_bytes=int(evidences_total_bytes),
        evidences_total_mb=round(int(evidences_total_bytes) / (1024 * 1024), 2),
        document_versions_total=document_versions_total,
        approvals_total=approvals_total,
        dossiers_total=dossiers_total,
        llm_reviews_total=llm_reviews_total,
        s3_bucket=storage_service.bucket_name,
        ollama_model=settings.OLLAMA_MODEL,
    )


@router.post("/integrity-check", response_model=IntegrityCheckResponse)
async def check_storage_integrity(
    scope: Literal["all", "evidences", "documents", "dossiers"] = "all",
    limit: int = Query(default=50, ge=1, le=500),
    max_file_size_mb: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    max_bytes = max_file_size_mb * 1024 * 1024
    targets: list[tuple[Literal["evidence", "document_version", "dossier"], int, str, str, int | None]] = []

    if scope in {"all", "evidences"}:
        evs = (
            await db.execute(select(Evidence).order_by(Evidence.id).limit(limit))
        ).scalars().all()
        for ev in evs:
            targets.append(("evidence", ev.id, ev.s3_key, ev.sha256_hash, ev.file_size))

    if scope in {"all", "documents"}:
        docs = (
            await db.execute(
                select(DocumentVersion).order_by(DocumentVersion.id).limit(limit)
            )
        ).scalars().all()
        for doc in docs:
            targets.append(("document_version", doc.id, doc.s3_key, doc.sha256_hash, None))

    if scope in {"all", "dossiers"}:
        dossiers = (
            await db.execute(select(Dossier).order_by(Dossier.id).limit(limit))
        ).scalars().all()
        for d in dossiers:
            targets.append(("dossier", d.id, d.s3_key, d.sha256_hash, None))

    results: list[IntegrityItemResult] = []
    counters = {
        "ok": 0,
        "hash_mismatch": 0,
        "missing_in_s3": 0,
        "s3_error": 0,
        "skipped_too_large": 0,
    }

    for entity_type, entity_id, s3_key, expected_hash, known_size in targets:
        if known_size is not None and known_size > max_bytes:
            counters["skipped_too_large"] += 1
            results.append(
                IntegrityItemResult(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    s3_key=s3_key,
                    expected_sha256=expected_hash,
                    status="skipped_too_large",
                    detail=f"Розмір ({round(known_size / (1024 * 1024), 2)} МБ) перевищує ліміт {max_file_size_mb} МБ",
                )
            )
            continue

        try:
            data = await asyncio.to_thread(storage_service.download_bytes, s3_key)
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code", "")
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                status_name: Literal["missing_in_s3", "s3_error"] = "missing_in_s3"
            else:
                status_name = "s3_error"
            counters[status_name] += 1
            results.append(
                IntegrityItemResult(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    s3_key=s3_key,
                    expected_sha256=expected_hash,
                    status=status_name,
                    detail=str(exc),
                )
            )
            continue
        except BotoCoreError as exc:
            counters["s3_error"] += 1
            results.append(
                IntegrityItemResult(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    s3_key=s3_key,
                    expected_sha256=expected_hash,
                    status="s3_error",
                    detail=str(exc),
                )
            )
            continue

        actual_hash = storage_service.compute_sha256(data)
        if actual_hash == expected_hash:
            counters["ok"] += 1
            results.append(
                IntegrityItemResult(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    s3_key=s3_key,
                    expected_sha256=expected_hash,
                    actual_sha256=actual_hash,
                    status="ok",
                )
            )
        else:
            counters["hash_mismatch"] += 1
            results.append(
                IntegrityItemResult(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    s3_key=s3_key,
                    expected_sha256=expected_hash,
                    actual_sha256=actual_hash,
                    status="hash_mismatch",
                    detail="Контрольна сума SHA-256 у S3 не збігається з БД (BR-2)",
                )
            )

    return IntegrityCheckResponse(
        checked_at=datetime.now(timezone.utc),
        scope=scope,
        total_scanned=len(targets),
        checked_ok=counters["ok"],
        hash_mismatch=counters["hash_mismatch"],
        missing_in_s3=counters["missing_in_s3"],
        s3_error=counters["s3_error"],
        skipped_too_large=counters["skipped_too_large"],
        results=results,
    )


@router.get("/llm-logs", response_model=list[AdminLLMLogSummary])
async def list_admin_llm_logs(
    protocol_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    query = select(LLMReviewLog).order_by(LLMReviewLog.id.desc()).limit(limit)
    if protocol_id is not None:
        query = query.where(LLMReviewLog.protocol_id == protocol_id)
    logs = (await db.execute(query)).scalars().all()
    return [
        AdminLLMLogSummary(
            id=log.id,
            protocol_id=log.protocol_id,
            checklist_id=log.checklist_id,
            requested_by_id=log.requested_by_id,
            model_name=log.model_name,
            prompt_length=len(log.prompt_text or ""),
            response_length=len(log.response_json or ""),
            created_at=log.created_at,
        )
        for log in logs
    ]


@router.get("/export")
async def export_metadata_backup(db: AsyncSession = Depends(get_db)):
    users = (await db.execute(select(User).order_by(User.id))).scalars().all()
    products = (await db.execute(select(Product).order_by(Product.id))).scalars().all()
    checklists = (
        await db.execute(select(Checklist).order_by(Checklist.id))
    ).scalars().all()
    requirements = (
        await db.execute(select(Requirement).order_by(Requirement.id))
    ).scalars().all()
    protocols = (
        await db.execute(select(TestProtocol).order_by(TestProtocol.id))
    ).scalars().all()
    measurements = (
        await db.execute(select(Measurement).order_by(Measurement.id))
    ).scalars().all()
    evidences = (
        await db.execute(select(Evidence).order_by(Evidence.id))
    ).scalars().all()
    doc_versions = (
        await db.execute(select(DocumentVersion).order_by(DocumentVersion.id))
    ).scalars().all()
    approvals = (
        await db.execute(select(Approval).order_by(Approval.id))
    ).scalars().all()
    dossiers = (await db.execute(select(Dossier).order_by(Dossier.id))).scalars().all()
    llm_logs = (
        await db.execute(select(LLMReviewLog).order_by(LLMReviewLog.id))
    ).scalars().all()

    exported_at = datetime.now(timezone.utc)
    snapshot = {
        "exported_at": exported_at.isoformat(),
        "note": "Експорт метаданих без хешів паролів; для повного резервного копіювання використовується pg_dump",
        "users": [
            {
                "id": u.id,
                "email": u.email,
                "full_name": u.full_name,
                "role": _as_str(u.role),
                "is_active": u.is_active,
                "created_at": u.created_at.isoformat(),
            }
            for u in users
        ],
        "products": [
            {
                "id": p.id,
                "serial_number": p.serial_number,
                "name": p.name,
                "qr_code": p.qr_code,
                "description": p.description,
                "created_at": p.created_at.isoformat(),
            }
            for p in products
        ],
        "checklists": [
            {
                "id": c.id,
                "title": c.title,
                "description": c.description,
                "created_by_id": c.created_by_id,
                "created_at": c.created_at.isoformat(),
            }
            for c in checklists
        ],
        "requirements": [
            {
                "id": r.id,
                "checklist_id": r.checklist_id,
                "code": r.code,
                "title": r.title,
                "description": r.description,
                "is_mandatory": r.is_mandatory,
            }
            for r in requirements
        ],
        "test_protocols": [
            {
                "id": tp.id,
                "product_id": tp.product_id,
                "checklist_id": tp.checklist_id,
                "executor_id": tp.executor_id,
                "title": tp.title,
                "conditions": tp.conditions,
                "min_temp_c": tp.min_temp_c,
                "max_temp_c": tp.max_temp_c,
                "min_current_a": tp.min_current_a,
                "max_current_a": tp.max_current_a,
                "status": _as_str(tp.status),
                "created_at": tp.created_at.isoformat(),
                "updated_at": tp.updated_at.isoformat(),
            }
            for tp in protocols
        ],
        "measurements": [
            {
                "id": m.id,
                "protocol_id": m.protocol_id,
                "device_id": m.device_id,
                "temperature_c": m.temperature_c,
                "current_a": m.current_a,
                "is_within_limits": m.is_within_limits,
                "is_signed": m.is_signed,
                "signed_by_id": m.signed_by_id,
                "signed_at": m.signed_at.isoformat() if m.signed_at else None,
                "measured_at": m.measured_at.isoformat(),
            }
            for m in measurements
        ],
        "evidences": [
            {
                "id": ev.id,
                "client_uuid": ev.client_uuid,
                "product_id": ev.product_id,
                "protocol_id": ev.protocol_id,
                "requirement_id": ev.requirement_id,
                "replaces_evidence_id": ev.replaces_evidence_id,
                "file_name": ev.file_name,
                "mime_type": ev.mime_type,
                "file_size": ev.file_size,
                "s3_key": ev.s3_key,
                "sha256_hash": ev.sha256_hash,
                "status": _as_str(ev.status),
                "uploaded_by_id": ev.uploaded_by_id,
                "uploaded_at": ev.uploaded_at.isoformat(),
            }
            for ev in evidences
        ],
        "document_versions": [
            {
                "id": dv.id,
                "protocol_id": dv.protocol_id,
                "version_number": dv.version_number,
                "doc_type": dv.doc_type,
                "s3_key": dv.s3_key,
                "sha256_hash": dv.sha256_hash,
                "author_id": dv.author_id,
                "status": _as_str(dv.status),
                "created_at": dv.created_at.isoformat(),
            }
            for dv in doc_versions
        ],
        "approvals": [
            {
                "id": ap.id,
                "document_version_id": ap.document_version_id,
                "evidence_id": ap.evidence_id,
                "reviewer_id": ap.reviewer_id,
                "decision": _as_str(ap.decision),
                "comment": ap.comment,
                "created_at": ap.created_at.isoformat(),
            }
            for ap in approvals
        ],
        "dossiers": [
            {
                "id": d.id,
                "product_id": d.product_id,
                "checklist_id": d.checklist_id,
                "generated_by_id": d.generated_by_id,
                "coverage_percent": d.coverage_percent,
                "s3_key": d.s3_key,
                "sha256_hash": d.sha256_hash,
                "created_at": d.created_at.isoformat(),
            }
            for d in dossiers
        ],
        "llm_review_logs": [
            {
                "id": log.id,
                "protocol_id": log.protocol_id,
                "checklist_id": log.checklist_id,
                "requested_by_id": log.requested_by_id,
                "model_name": log.model_name,
                "prompt_text": log.prompt_text,
                "response_json": log.response_json,
                "created_at": log.created_at.isoformat(),
            }
            for log in llm_logs
        ],
    }

    manifest = {
        "exported_at": exported_at.isoformat(),
        "counts": {k: len(v) for k, v in snapshot.items() if isinstance(v, list)},
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        zf.writestr(
            "db_snapshot.json",
            json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    zip_bytes = buf.getvalue()
    sha256_hash = storage_service.compute_sha256(zip_bytes)
    timestamp = exported_at.strftime("%Y%m%d_%H%M%S")
    filename = quote(f"proofbase_metadata_backup_{timestamp}.zip")

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "X-Backup-SHA256": sha256_hash,
        },
    )
