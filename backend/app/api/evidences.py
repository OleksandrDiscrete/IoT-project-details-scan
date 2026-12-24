import asyncio
from pathlib import Path
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.models.product import Product, Requirement
from app.models.protocol import Evidence, ProtocolStatus, TestProtocol
from app.models.user import User, UserRole
from app.schemas.evidence import EvidenceResponse
from app.services.audit_log import log_action
from app.services.storage import storage_service

router = APIRouter(prefix="/evidences", tags=["Evidences"])

MAX_UPLOAD_SIZE_BYTES = 50 * 1024 * 1024  # 50 МБ
LOCKED_PROTOCOL_STATUSES = {ProtocolStatus.APPROVED, ProtocolStatus.ARCHIVED}


async def _read_file_with_limit(file: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Файл перевищує дозволений ліміт ({max_bytes // (1024 * 1024)} МБ)",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/", response_model=EvidenceResponse, status_code=status.HTTP_201_CREATED)
async def upload_evidence(
    response: Response,
    client_uuid: str = Form(..., min_length=1, max_length=64),
    product_id: int = Form(...),
    protocol_id: int = Form(...),
    requirement_id: int = Form(...),
    replaces_evidence_id: int | None = Form(default=None),
    file: UploadFile = File(...),
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    # BR-4: перевірка ідемпотентності за client_uuid
    existing_result = await db.execute(
        select(Evidence).where(Evidence.client_uuid == client_uuid)
    )
    existing = existing_result.scalar_one_or_none()
    if existing:
        response.status_code = status.HTTP_200_OK
        return existing

    product = await db.get(Product, product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Виріб із вказаним product_id не знайдено",
        )

    protocol = await db.get(TestProtocol, protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол із вказаним protocol_id не знайдено",
        )
    if protocol.product_id != product_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Протокол належить іншому виробу (BR-1)",
        )
    if ProtocolStatus(protocol.status) in LOCKED_PROTOCOL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Завантажувати докази в протокол зі статусом '{protocol.status}' заборонено",
        )

    requirement = await db.get(Requirement, requirement_id)
    if not requirement:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Вимогу із вказаним requirement_id не знайдено",
        )
    if requirement.checklist_id != protocol.checklist_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Вимога не входить до контрольного переліку цього протоколу (BR-1)",
        )

    if replaces_evidence_id is not None:
        old_evidence = await db.get(Evidence, replaces_evidence_id)
        if not old_evidence:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Попередній доказ із вказаним replaces_evidence_id не знайдено",
            )
        if (
            old_evidence.product_id != product_id
            or old_evidence.protocol_id != protocol_id
            or old_evidence.requirement_id != requirement_id
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Заміна має стосуватися того самого виробу, протоколу та вимоги (BR-2)",
            )

    file_bytes = await _read_file_with_limit(file, MAX_UPLOAD_SIZE_BYTES)
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Файл доказу порожній",
        )

    original_name = Path(file.filename or "evidence.bin").name
    suffix = Path(original_name).suffix.lower()
    mime_type = file.content_type or "application/octet-stream"
    sha256_hash = storage_service.compute_sha256(file_bytes)
    s3_key = f"products/{product_id}/protocols/{protocol_id}/{client_uuid}{suffix}"

    try:
        await asyncio.to_thread(
            storage_service.upload_bytes, s3_key, file_bytes, mime_type
        )
    except (ClientError, BotoCoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Помилка завантаження файлу в S3-сховище: {exc}",
        ) from exc

    evidence = Evidence(
        client_uuid=client_uuid,
        product_id=product_id,
        protocol_id=protocol_id,
        requirement_id=requirement_id,
        replaces_evidence_id=replaces_evidence_id,
        file_name=original_name,
        mime_type=mime_type,
        file_size=len(file_bytes),
        s3_key=s3_key,
        sha256_hash=sha256_hash,
        uploaded_by_id=current_user.id,
    )
    db.add(evidence)
    try:
        await db.flush()
        await log_action(
            db,
            user_id=current_user.id,
            action="evidence.upload",
            entity="evidence",
            entity_id=evidence.id,
            details={
                "client_uuid": client_uuid,
                "product_id": product_id,
                "protocol_id": protocol_id,
                "requirement_id": requirement_id,
                "replaces_evidence_id": replaces_evidence_id,
                "file_name": original_name,
                "file_size": len(file_bytes),
                "sha256_hash": sha256_hash,
            },
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        retry_result = await db.execute(
            select(Evidence).where(Evidence.client_uuid == client_uuid)
        )
        raced_evidence = retry_result.scalar_one_or_none()
        if raced_evidence:
            response.status_code = status.HTTP_200_OK
            return raced_evidence
        raise

    await db.refresh(evidence)
    return evidence


@router.get("/", response_model=list[EvidenceResponse])
async def list_evidences(
    protocol_id: int | None = None,
    requirement_id: int | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Evidence).order_by(Evidence.id)
    if protocol_id is not None:
        query = query.where(Evidence.protocol_id == protocol_id)
    if requirement_id is not None:
        query = query.where(Evidence.requirement_id == requirement_id)
    result = await db.execute(query)
    return result.scalars().all()


@router.get("/{evidence_id}", response_model=EvidenceResponse)
async def get_evidence(
    evidence_id: int,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    evidence = await db.get(Evidence, evidence_id)
    if not evidence:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Доказ не знайдено",
        )
    return evidence


@router.get("/{evidence_id}/download")
async def download_evidence(
    evidence_id: int,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    evidence = await db.get(Evidence, evidence_id)
    if not evidence:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Доказ не знайдено",
        )

    try:
        data = await asyncio.to_thread(storage_service.download_bytes, evidence.s3_key)
    except (ClientError, BotoCoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Помилка читання файлу з S3-сховища: {exc}",
        ) from exc

    actual_hash = storage_service.compute_sha256(data)
    if actual_hash != evidence.sha256_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Порушення цілісності доказу: SHA-256 не збігається (BR-2)",
        )

    encoded_name = quote(evidence.file_name)
    return Response(
        content=data,
        media_type=evidence.mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
            "X-Evidence-SHA256": actual_hash,
        },
    )
