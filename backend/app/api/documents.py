import asyncio
import mimetypes
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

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
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.models.document import Approval, ApprovalDecision, DocumentVersion
from app.models.product import Requirement
from app.models.protocol import Evidence, EvidenceStatus, ProtocolStatus, TestProtocol
from app.models.user import User, UserRole
from app.schemas.document import (
    ApprovalCreate,
    ApprovalResponse,
    CoverageRequirementItem,
    DocType,
    DocumentVersionResponse,
    ProtocolCoverageResponse,
)
from app.services.storage import storage_service

documents_router = APIRouter(prefix="/documents", tags=["Documents & Coverage"])
approvals_router = APIRouter(prefix="/approvals", tags=["Approvals"])

REVIEWER_ROLES = {
    UserRole.REVIEWER.value,
    UserRole.MANAGER.value,
    UserRole.ADMIN.value,
}
LOCKED_PROTOCOL_STATUSES = {ProtocolStatus.APPROVED, ProtocolStatus.ARCHIVED}
MAX_UPLOAD_SIZE_BYTES = 50 * 1024 * 1024  # 50 МБ


def _as_str(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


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


async def compute_protocol_coverage(
    protocol_id: int, db: AsyncSession
) -> ProtocolCoverageResponse:
    protocol = await db.get(TestProtocol, protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол не знайдено",
        )

    req_result = await db.execute(
        select(Requirement)
        .where(Requirement.checklist_id == protocol.checklist_id)
        .order_by(Requirement.id)
    )
    requirements = req_result.scalars().all()

    ev_result = await db.execute(
        select(Evidence).where(Evidence.protocol_id == protocol_id)
    )
    all_evidences = ev_result.scalars().all()

    superseded_ids = {
        ev.replaces_evidence_id
        for ev in all_evidences
        if ev.replaces_evidence_id is not None
    }
    active_evidences = [ev for ev in all_evidences if ev.id not in superseded_ids]

    items: list[CoverageRequirementItem] = []
    missing_mandatory_codes: list[str] = []
    mandatory_total = 0
    approved_mandatory = 0
    approved_total = 0
    with_pending_evidence = 0

    for req in requirements:
        req_evs = [ev for ev in active_evidences if ev.requirement_id == req.id]
        approved_cnt = sum(
            1 for ev in req_evs if ev.status == EvidenceStatus.APPROVED
        )
        pending_cnt = sum(1 for ev in req_evs if ev.status == EvidenceStatus.PENDING)
        rejected_cnt = sum(
            1 for ev in req_evs if ev.status == EvidenceStatus.REJECTED
        )
        is_covered = approved_cnt > 0

        if is_covered:
            approved_total += 1
        elif pending_cnt > 0:
            with_pending_evidence += 1

        if req.is_mandatory:
            mandatory_total += 1
            if is_covered:
                approved_mandatory += 1
            else:
                missing_mandatory_codes.append(req.code)

        items.append(
            CoverageRequirementItem(
                requirement_id=req.id,
                code=req.code,
                title=req.title,
                is_mandatory=req.is_mandatory,
                is_covered=is_covered,
                approved_evidences=approved_cnt,
                pending_evidences=pending_cnt,
                rejected_evidences=rejected_cnt,
            )
        )

    total_reqs = len(requirements)
    total_coverage = (
        round((approved_total / total_reqs) * 100, 2) if total_reqs else 0.0
    )
    mandatory_coverage = (
        round((approved_mandatory / mandatory_total) * 100, 2)
        if mandatory_total
        else total_coverage
    )

    return ProtocolCoverageResponse(
        protocol_id=protocol.id,
        product_id=protocol.product_id,
        checklist_id=protocol.checklist_id,
        total_requirements=total_reqs,
        mandatory_requirements=mandatory_total,
        approved_mandatory=approved_mandatory,
        approved_total=approved_total,
        with_pending_evidence=with_pending_evidence,
        coverage_percent=mandatory_coverage,
        total_coverage_percent=total_coverage,
        missing_mandatory_codes=missing_mandatory_codes,
        requirements=items,
    )


@documents_router.post(
    "/versions",
    response_model=DocumentVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document_version(
    protocol_id: int = Form(...),
    doc_type: DocType = Form(...),
    file: UploadFile = File(...),
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    protocol = await db.get(TestProtocol, protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол із вказаним protocol_id не знайдено",
        )
    if ProtocolStatus(protocol.status) in LOCKED_PROTOCOL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Завантажувати документи в протокол зі статусом '{protocol.status}' заборонено",
        )

    file_bytes = await _read_file_with_limit(file, MAX_UPLOAD_SIZE_BYTES)
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Файл документа порожній",
        )

    max_ver_result = await db.execute(
        select(func.max(DocumentVersion.version_number)).where(
            DocumentVersion.protocol_id == protocol_id,
            DocumentVersion.doc_type == doc_type.value,
        )
    )
    next_version = (max_ver_result.scalar_one_or_none() or 0) + 1

    original_name = Path(file.filename or f"{doc_type.value}.bin").name
    suffix = Path(original_name).suffix.lower()
    mime_type = file.content_type or "application/octet-stream"
    sha256_hash = storage_service.compute_sha256(file_bytes)
    s3_key = (
        f"products/{protocol.product_id}/protocols/{protocol_id}"
        f"/docs/{doc_type.value}/v{next_version}_{uuid4().hex[:8]}{suffix}"
    )

    try:
        await asyncio.to_thread(
            storage_service.upload_bytes, s3_key, file_bytes, mime_type
        )
    except (ClientError, BotoCoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Помилка завантаження документа в S3-сховище: {exc}",
        ) from exc

    doc_version = DocumentVersion(
        protocol_id=protocol_id,
        version_number=next_version,
        doc_type=doc_type.value,
        s3_key=s3_key,
        sha256_hash=sha256_hash,
        author_id=current_user.id,
    )
    db.add(doc_version)
    await db.commit()
    await db.refresh(doc_version)
    return doc_version


@documents_router.get("/versions", response_model=list[DocumentVersionResponse])
async def list_document_versions(
    protocol_id: int | None = None,
    doc_type: DocType | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(DocumentVersion).order_by(
        DocumentVersion.protocol_id,
        DocumentVersion.doc_type,
        DocumentVersion.version_number,
    )
    if protocol_id is not None:
        query = query.where(DocumentVersion.protocol_id == protocol_id)
    if doc_type is not None:
        query = query.where(DocumentVersion.doc_type == doc_type.value)
    result = await db.execute(query)
    return result.scalars().all()


@documents_router.get("/versions/{version_id}/download")
async def download_document_version(
    version_id: int,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    doc_version = await db.get(DocumentVersion, version_id)
    if not doc_version:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Версію документа не знайдено",
        )

    try:
        data = await asyncio.to_thread(
            storage_service.download_bytes, doc_version.s3_key
        )
    except (ClientError, BotoCoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Помилка читання документа з S3-сховища: {exc}",
        ) from exc

    actual_hash = storage_service.compute_sha256(data)
    if actual_hash != doc_version.sha256_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Порушення цілісності документа: SHA-256 не збігається (BR-2)",
        )

    file_name = Path(doc_version.s3_key).name
    media_type = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    encoded_name = quote(file_name)
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
            "X-Document-SHA256": actual_hash,
        },
    )


@documents_router.get(
    "/protocols/{protocol_id}/coverage",
    response_model=ProtocolCoverageResponse,
)
async def get_protocol_coverage(
    protocol_id: int,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await compute_protocol_coverage(protocol_id, db)


@approvals_router.post(
    "/",
    response_model=ApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_approval(
    payload: ApprovalCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if payload.document_version_id is not None:
        doc = await db.get(DocumentVersion, payload.document_version_id)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Версію документа не знайдено",
            )
        protocol = await db.get(TestProtocol, doc.protocol_id)
        if protocol and ProtocolStatus(protocol.status) in LOCKED_PROTOCOL_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Погоджувати документи у протоколі зі статусом '{protocol.status}' заборонено",
            )
        # BR-5: перевірка конфлікту інтересів до перевірки ролі
        if doc.author_id == current_user.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Автор не може погоджувати власну версію документа (BR-5)",
            )
        if _as_str(current_user.role) not in REVIEWER_ROLES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Погоджувати документи може лише reviewer, manager або admin",
            )
        if doc.status != "pending":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Рішення щодо цієї версії вже винесено ('{doc.status}'). "
                    "Завантажте нову версію документа."
                ),
            )
        doc.status = payload.decision.value
    else:
        evidence = await db.get(Evidence, payload.evidence_id)
        if not evidence:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Доказ не знайдено",
            )
        protocol = await db.get(TestProtocol, evidence.protocol_id)
        if protocol and ProtocolStatus(protocol.status) in LOCKED_PROTOCOL_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Погоджувати докази у протоколі зі статусом '{protocol.status}' заборонено",
            )
        # BR-5: перевірка конфлікту інтересів до перевірки ролі
        if evidence.uploaded_by_id == current_user.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Автор доказу не може погоджувати власний доказ (BR-5)",
            )
        if _as_str(current_user.role) not in REVIEWER_ROLES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Погоджувати докази може лише reviewer, manager або admin",
            )
        if evidence.status != EvidenceStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Рішення щодо цього доказу вже винесено ('{evidence.status}'). "
                    "Завантажте виправлення через replaces_evidence_id."
                ),
            )
        evidence.status = (
            EvidenceStatus.APPROVED
            if payload.decision == ApprovalDecision.APPROVED
            else EvidenceStatus.REJECTED
        )

    approval = Approval(
        document_version_id=payload.document_version_id,
        evidence_id=payload.evidence_id,
        reviewer_id=current_user.id,
        decision=payload.decision.value,
        comment=payload.comment,
    )
    db.add(approval)
    await db.commit()
    await db.refresh(approval)
    return approval


@approvals_router.get("/", response_model=list[ApprovalResponse])
async def list_approvals(
    document_version_id: int | None = None,
    evidence_id: int | None = None,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Approval).order_by(Approval.id)
    if document_version_id is not None:
        query = query.where(Approval.document_version_id == document_version_id)
    if evidence_id is not None:
        query = query.where(Approval.evidence_id == evidence_id)
    result = await db.execute(query)
    return result.scalars().all()
