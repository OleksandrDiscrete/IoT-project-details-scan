import asyncio
import secrets
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.deps import require_roles
from app.core.security import hash_password
from app.models.audit_log import AuditLog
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
    AuditLogResponse,
    BackupImportResponse,
    IntegrityCheckResponse,
    IntegrityItemResult,
    UserAnonymizeResponse,
)
from app.schemas.user import UserResponse
from app.services.audit_log import log_action
from app.services.backup import (
    BACKUP_TABLE_ORDER,
    build_encrypted_backup,
    deserialize_row,
    parse_encrypted_backup,
    serialize_value,
)
from app.services.storage import storage_service

router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(require_roles(UserRole.ADMIN))],
)

MAX_BACKUP_SIZE_BYTES = 50 * 1024 * 1024  # 50 МБ
ANONYMIZED_EMAIL_DOMAIN = "@deleted.invalid"
PII_DETAIL_KEYS = {"email", "full_name", "actor_email"}


def _as_str(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_anonymized(user: User) -> bool:
    return user.email.endswith(ANONYMIZED_EMAIL_DOMAIN)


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

    previous_role = _as_str(user.role)
    if previous_role == UserRole.ADMIN.value and payload.role != UserRole.ADMIN:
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
    await log_action(
        db,
        user_id=current_admin.id,
        action="admin.user_role_change",
        entity="user",
        entity_id=user.id,
        details={"from_role": previous_role, "to_role": _as_str(payload.role)},
    )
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

    if _is_anonymized(user) and payload.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Знеособлений обліковий запис не можна повторно активувати (BR-11)",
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

    previous_status = user.is_active
    user.is_active = payload.is_active
    await log_action(
        db,
        user_id=current_admin.id,
        action="admin.user_status_change",
        entity="user",
        entity_id=user.id,
        details={"from_active": previous_status, "to_active": payload.is_active},
    )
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
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача не знайдено",
        )
    if _is_anonymized(user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Неможливо скинути пароль знеособленому обліковому запису (BR-11)",
        )

    user.hashed_password = hash_password(payload.new_password)
    await log_action(
        db,
        user_id=current_admin.id,
        action="admin.user_password_reset",
        entity="user",
        entity_id=user.id,
        details={"reset_by_admin": True},
    )
    await db.commit()
    await db.refresh(user)
    return AdminActionResponse(
        user_id=user.id,
        email=user.email,
        role=_as_str(user.role),
        is_active=user.is_active,
        message="Пароль користувача успішно скинуто",
    )


@router.post("/users/{user_id}/anonymize", response_model=UserAnonymizeResponse)
async def anonymize_user(
    user_id: int,
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    if user_id == current_admin.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Адміністратор не може знеособити власний обліковий запис",
        )

    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача не знайдено",
        )
    if _is_anonymized(user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Користувача вже знеособлено (BR-11)",
        )
    if (
        _as_str(user.role) == UserRole.ADMIN.value
        and user.is_active
        and await _count_other_active_admins(db, user.id) == 0
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Неможливо знеособити останнього активного адміністратора",
        )

    previous_role = _as_str(user.role)
    # Зберігаємо рядок і всі FK-зв'язки, затираючи персональні дані та пароль
    user.email = f"anonymized-{user.id}{ANONYMIZED_EMAIL_DOMAIN}"
    user.full_name = f"Deleted User #{user.id}"
    user.hashed_password = hash_password(secrets.token_urlsafe(32))
    user.is_active = False

    # Зачищаємо можливі ПДн у попередніх записах журналу дій
    logs_res = await db.execute(
        select(AuditLog).where(
            or_(
                AuditLog.user_id == user.id,
                (AuditLog.entity == "user") & (AuditLog.entity_id == user.id),
            )
        )
    )
    scrubbed_count = 0
    for entry in logs_res.scalars().all():
        if isinstance(entry.details, dict) and any(
            key in entry.details for key in PII_DETAIL_KEYS
        ):
            cleaned = dict(entry.details)
            for key in PII_DETAIL_KEYS:
                if key in cleaned:
                    cleaned[key] = "[anonymized]"
            entry.details = cleaned
            scrubbed_count += 1

    await log_action(
        db,
        user_id=current_admin.id,
        action="admin.user_anonymize",
        entity="user",
        entity_id=user.id,
        details={
            "previous_role": previous_role,
            "scrubbed_audit_records": scrubbed_count,
        },
    )
    await db.commit()
    await db.refresh(user)
    return UserAnonymizeResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        scrubbed_audit_records=scrubbed_count,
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
    audit_logs_total = (await db.execute(select(func.count(AuditLog.id)))).scalar_one()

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
        audit_logs_total=audit_logs_total,
        s3_bucket=storage_service.bucket_name,
        ollama_model=settings.OLLAMA_MODEL,
    )


@router.post("/integrity-check", response_model=IntegrityCheckResponse)
async def check_storage_integrity(
    scope: Literal["all", "evidences", "documents", "dossiers"] = "all",
    limit: int = Query(default=50, ge=1, le=500),
    max_file_size_mb: int = Query(default=50, ge=1, le=500),
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    max_bytes = max_file_size_mb * 1024 * 1024
    targets: list[
        tuple[Literal["evidence", "document_version", "dossier"], int, str, str, int | None]
    ] = []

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

    await log_action(
        db,
        user_id=current_admin.id,
        action="admin.integrity_check",
        entity="storage",
        details={
            "scope": scope,
            "total_scanned": len(targets),
            "checked_ok": counters["ok"],
            "hash_mismatch": counters["hash_mismatch"],
            "missing_in_s3": counters["missing_in_s3"],
            "s3_error": counters["s3_error"],
            "skipped_too_large": counters["skipped_too_large"],
        },
    )
    await db.commit()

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


@router.get("/audit-log", response_model=list[AuditLogResponse])
async def get_audit_log(
    user_id: int | None = None,
    action: str | None = None,
    entity: str | None = None,
    entity_id: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    query = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if user_id is not None:
        query = query.where(AuditLog.user_id == user_id)
    if action is not None:
        query = query.where(AuditLog.action == action)
    if entity is not None:
        query = query.where(AuditLog.entity == entity)
    if entity_id is not None:
        query = query.where(AuditLog.entity_id == entity_id)
    if date_from is not None:
        query = query.where(AuditLog.created_at >= _ensure_utc(date_from))
    if date_to is not None:
        query = query.where(AuditLog.created_at <= _ensure_utc(date_to))

    result = await db.execute(query.offset(offset).limit(limit))
    return result.scalars().all()


@router.get("/export")
async def export_metadata_backup(
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    # Включно з users.hashed_password і audit_logs, щоб копія була придатною
    # для повного відновлення; безпека забезпечується шифруванням Fernet (BR-12).
    tables_data: dict[str, list[dict[str, Any]]] = {}
    for table_name in BACKUP_TABLE_ORDER:
        table = Base.metadata.tables[table_name]
        rows = (await db.execute(select(table).order_by(table.c.id))).mappings().all()
        tables_data[table_name] = [
            {col: serialize_value(val) for col, val in row.items()} for row in rows
        ]

    try:
        encrypted_bytes, sha256_encrypted, sha256_plain = build_encrypted_backup(
            tables_data, settings.BACKUP_ENCRYPTION_KEY
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    await log_action(
        db,
        user_id=current_admin.id,
        action="backup.export",
        entity="backup",
        details={
            "sha256_encrypted": sha256_encrypted,
            "sha256_plain": sha256_plain,
            "counts": {name: len(rows) for name, rows in tables_data.items()},
        },
    )
    await db.commit()

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = quote(f"proofbase_metadata_backup_{timestamp}.zip.enc")
    return Response(
        content=encrypted_bytes,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "X-Backup-Encrypted": "fernet",
            "X-Backup-SHA256": sha256_encrypted,
            "X-Backup-Plain-SHA256": sha256_plain,
        },
    )


@router.post("/import", response_model=BackupImportResponse)
async def import_metadata_backup(
    file: UploadFile = File(...),
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > MAX_BACKUP_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Файл резервної копії перевищує ліміт 50 МБ",
            )
        chunks.append(chunk)
    encrypted_bytes = b"".join(chunks)
    if not encrypted_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Файл резервної копії порожній",
        )

    try:
        tables_data, plain_sha256 = parse_encrypted_backup(
            encrypted_bytes, settings.BACKUP_ENCRYPTION_KEY
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    actor_id = current_admin.id
    restored_counts: dict[str, int] = {}

    try:
        await db.execute(
            text(
                f"TRUNCATE TABLE {', '.join(reversed(BACKUP_TABLE_ORDER))} "
                "RESTART IDENTITY CASCADE"
            )
        )

        # Двофазна вставка для самопосилання evidences.replaces_evidence_id
        pending_replacements: list[tuple[int, int]] = []
        for table_name in BACKUP_TABLE_ORDER:
            table = Base.metadata.tables[table_name]
            raw_rows = tables_data.get(table_name, [])
            parsed_rows = [deserialize_row(table, row) for row in raw_rows]

            if table_name == "evidences":
                for row in parsed_rows:
                    rep_id = row.get("replaces_evidence_id")
                    if rep_id is not None:
                        pending_replacements.append((row["id"], rep_id))
                        row["replaces_evidence_id"] = None

            if parsed_rows:
                await db.execute(table.insert(), parsed_rows)
            restored_counts[table_name] = len(parsed_rows)

        if pending_replacements:
            ev_table = Base.metadata.tables["evidences"]
            for ev_id, rep_id in pending_replacements:
                await db.execute(
                    ev_table.update()
                    .where(ev_table.c.id == ev_id)
                    .values(replaces_evidence_id=rep_id)
                )

        # Синхронізація лічильників автоінкременту PostgreSQL перед записом у журнал
        for table_name in BACKUP_TABLE_ORDER:
            await db.execute(
                text(
                    "SELECT setval("
                    f"pg_get_serial_sequence('{table_name}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table_name}), 1), "
                    f"(SELECT MAX(id) IS NOT NULL FROM {table_name})"
                    ")"
                )
            )

        actor_exists = (await db.get(User, actor_id)) is not None
        await log_action(
            db,
            user_id=actor_id if actor_exists else None,
            action="backup.import",
            entity="backup",
            details={
                "plain_sha256": plain_sha256,
                "restored_counts": restored_counts,
                "actor_id_missing_in_snapshot": not actor_exists,
            },
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Помилка відновлення з резервної копії (транзакцію відкочено): {exc}",
        ) from exc

    return BackupImportResponse(
        status="restored",
        plain_sha256=plain_sha256,
        restored_counts=restored_counts,
        restored_at=datetime.now(timezone.utc),
    )
