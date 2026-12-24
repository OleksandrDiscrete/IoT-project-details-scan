import asyncio
import io
import json
import zipfile
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.documents import compute_protocol_coverage
from app.core.database import get_db
from app.core.deps import require_roles
from app.models.document import Approval, DocumentVersion, Dossier, LLMReviewLog
from app.models.product import Checklist, Product
from app.models.protocol import Evidence, EvidenceStatus, Measurement, TestProtocol
from app.models.user import User, UserRole
from app.schemas.audit import (
    DossierCreate,
    DossierResponse,
    LLMReviewRequest,
    LLMReviewResponse,
)
from app.services.audit_log import log_action
from app.services.ollama import build_audit_prompt, run_ollama_review
from app.services.storage import storage_service

dossiers_router = APIRouter(prefix="/dossiers", tags=["Dossiers"])
llm_router = APIRouter(prefix="/llm-reviews", tags=["LLM Review (Ollama)"])


def _as_str(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


def _to_llm_response(log: LLMReviewLog) -> LLMReviewResponse:
    try:
        parsed = json.loads(log.response_json)
        if not isinstance(parsed, dict):
            parsed = {"result": parsed}
    except json.JSONDecodeError:
        parsed = {"raw_response": log.response_json, "parse_error": True}

    return LLMReviewResponse(
        id=log.id,
        protocol_id=log.protocol_id,
        checklist_id=log.checklist_id,
        requested_by_id=log.requested_by_id,
        model_name=log.model_name,
        prompt_text=log.prompt_text,
        response_json=log.response_json,
        parsed_response=parsed,
        created_at=log.created_at,
    )


def _format_range(low: float | None, high: float | None, unit: str) -> str:
    if low is not None and high is not None:
        return f"{low}..{high} {unit}"
    if low is not None:
        return f">= {low} {unit}"
    if high is not None:
        return f"<= {high} {unit}"
    return f"без обмежень ({unit})"


@dossiers_router.post(
    "/", response_model=DossierResponse, status_code=status.HTTP_201_CREATED
)
async def generate_dossier(
    payload: DossierCreate,
    current_user: User = Depends(require_roles(UserRole.MANAGER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    protocol = await db.get(TestProtocol, payload.protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол із вказаним protocol_id не знайдено",
        )

    product = await db.get(Product, protocol.product_id)
    checklist = await db.get(Checklist, protocol.checklist_id)
    coverage = await compute_protocol_coverage(protocol.id, db)

    measurements_res = await db.execute(
        select(Measurement)
        .where(Measurement.protocol_id == protocol.id)
        .order_by(Measurement.measured_at, Measurement.id)
    )
    measurements = measurements_res.scalars().all()

    evidences_res = await db.execute(
        select(Evidence)
        .where(Evidence.protocol_id == protocol.id)
        .order_by(Evidence.id)
    )
    all_evidences = evidences_res.scalars().all()
    superseded_ids = {
        ev.replaces_evidence_id
        for ev in all_evidences
        if ev.replaces_evidence_id is not None
    }
    approved_evidences = [
        ev
        for ev in all_evidences
        if ev.id not in superseded_ids
        and _as_str(ev.status) == EvidenceStatus.APPROVED.value
    ]

    docs_res = await db.execute(
        select(DocumentVersion)
        .where(DocumentVersion.protocol_id == protocol.id)
        .order_by(DocumentVersion.doc_type, DocumentVersion.version_number)
    )
    all_doc_versions = docs_res.scalars().all()
    approved_docs = [
        doc for doc in all_doc_versions if _as_str(doc.status) == "approved"
    ]

    # BR-9: не формуємо досьє без жодного схваленого доказу чи погодженого документа
    if not approved_evidences and not approved_docs:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Неможливо сформувати досьє: протокол не має жодного схваленого "
                "доказу або погодженої версії документа (BR-9)"
            ),
        )

    excluded_unapproved = {
        "evidences_pending": sum(
            1
            for ev in all_evidences
            if ev.id not in superseded_ids
            and _as_str(ev.status) == EvidenceStatus.PENDING.value
        ),
        "evidences_rejected": sum(
            1
            for ev in all_evidences
            if ev.id not in superseded_ids
            and _as_str(ev.status) == EvidenceStatus.REJECTED.value
        ),
        "evidences_superseded": sum(
            1 for ev in all_evidences if ev.id in superseded_ids
        ),
        "documents_pending": sum(
            1 for d in all_doc_versions if _as_str(d.status) == "pending"
        ),
        "documents_rejected": sum(
            1 for d in all_doc_versions if _as_str(d.status) == "rejected"
        ),
        "documents_returned": sum(
            1 for d in all_doc_versions if _as_str(d.status) == "returned"
        ),
        "documents_superseded": sum(
            1 for d in all_doc_versions if _as_str(d.status) == "superseded"
        ),
    }

    ev_ids = [ev.id for ev in approved_evidences]
    doc_ids = [doc.id for doc in approved_docs]
    approvals: list[Approval] = []
    approval_filters = []
    if ev_ids:
        approval_filters.append(Approval.evidence_id.in_(ev_ids))
    if doc_ids:
        approval_filters.append(Approval.document_version_id.in_(doc_ids))
    if approval_filters:
        approvals_res = await db.execute(
            select(Approval).where(or_(*approval_filters)).order_by(Approval.id)
        )
        approvals = list(approvals_res.scalars().all())

    generated_at = datetime.now(timezone.utc)
    manifest = {
        "generated_at": generated_at.isoformat(),
        "generated_by_id": current_user.id,
        "br9_filter": "approved_only",
        "excluded_unapproved": excluded_unapproved,
        "product": {
            "id": product.id,
            "serial_number": product.serial_number,
            "name": product.name,
            "qr_code": product.qr_code,
        },
        "checklist": {
            "id": checklist.id,
            "title": checklist.title,
        },
        "protocol": {
            "id": protocol.id,
            "title": protocol.title,
            "status": _as_str(protocol.status),
            "conditions": protocol.conditions,
            "limits": {
                "min_temp_c": protocol.min_temp_c,
                "max_temp_c": protocol.max_temp_c,
                "min_current_a": protocol.min_current_a,
                "max_current_a": protocol.max_current_a,
            },
        },
        "coverage": coverage.model_dump(mode="json"),
        "measurements": [
            {
                "id": m.id,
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
                "requirement_id": ev.requirement_id,
                "replaces_evidence_id": ev.replaces_evidence_id,
                "is_superseded": False,
                "file_name": ev.file_name,
                "mime_type": ev.mime_type,
                "file_size": ev.file_size,
                "s3_key": ev.s3_key,
                "sha256_hash": ev.sha256_hash,
                "status": _as_str(ev.status),
                "uploaded_by_id": ev.uploaded_by_id,
                "uploaded_at": ev.uploaded_at.isoformat(),
            }
            for ev in approved_evidences
        ],
        "document_versions": [
            {
                "id": doc.id,
                "doc_type": _as_str(doc.doc_type),
                "version_number": doc.version_number,
                "s3_key": doc.s3_key,
                "sha256_hash": doc.sha256_hash,
                "author_id": doc.author_id,
                "status": _as_str(doc.status),
                "created_at": doc.created_at.isoformat(),
            }
            for doc in approved_docs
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
    }

    summary_lines = [
        "ProofBase — Підсумкове досьє аудиту (BR-9: лише погоджені матеріали)",
        f"Дата формування (UTC): {generated_at.isoformat()}",
        f"Виріб: {product.name} ({product.serial_number}, QR: {product.qr_code})",
        f"Чекліст: {checklist.title}",
        f"Протокол #{protocol.id}: {protocol.title} (статус: {_as_str(protocol.status)})",
        f"Покриття обов'язкових вимог: {coverage.coverage_percent}%",
        f"Загальне покриття вимог: {coverage.total_coverage_percent}%",
        f"Відсутні обов'язкові вимоги: {', '.join(coverage.missing_mandatory_codes) or 'немає'}",
        f"Кількість вимірювань ESP32: {len(measurements)}",
        f"Включено схвалених доказів: {len(approved_evidences)}",
        f"Включено погоджених версій документів: {len(approved_docs)}",
        f"Включено рішень погодження: {len(approvals)}",
        f"Виключено непогоджених/замінених матеріалів: {json.dumps(excluded_unapproved, ensure_ascii=False)}",
    ]

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        zf.writestr("summary.txt", "\n".join(summary_lines).encode("utf-8"))

        if payload.include_files:
            for ev in approved_evidences:
                try:
                    file_bytes = await asyncio.to_thread(
                        storage_service.download_bytes, ev.s3_key
                    )
                except (ClientError, BotoCoreError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=f"Помилка читання доказу #{ev.id} із S3: {exc}",
                    ) from exc

                actual_hash = storage_service.compute_sha256(file_bytes)
                if actual_hash != ev.sha256_hash:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Порушення цілісності доказу #{ev.id}: SHA-256 не збігається (BR-2)",
                    )
                safe_name = Path(ev.file_name or f"evidence_{ev.id}.bin").name
                zf.writestr(f"evidences/{ev.id}_{safe_name}", file_bytes)

            for doc in approved_docs:
                try:
                    doc_bytes = await asyncio.to_thread(
                        storage_service.download_bytes, doc.s3_key
                    )
                except (ClientError, BotoCoreError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=f"Помилка читання документа #{doc.id} із S3: {exc}",
                    ) from exc

                actual_hash = storage_service.compute_sha256(doc_bytes)
                if actual_hash != doc.sha256_hash:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Порушення цілісності документа #{doc.id}: SHA-256 не збігається (BR-2)",
                    )
                doc_name = Path(doc.s3_key).name
                zf.writestr(
                    f"documents/{_as_str(doc.doc_type)}_v{doc.version_number}_{doc_name}",
                    doc_bytes,
                )

    zip_bytes = zip_buffer.getvalue()
    sha256_hash = storage_service.compute_sha256(zip_bytes)
    s3_key = (
        f"products/{product.id}/dossiers/"
        f"protocol_{protocol.id}_{uuid4().hex[:8]}.zip"
    )

    try:
        await asyncio.to_thread(
            storage_service.upload_bytes, s3_key, zip_bytes, "application/zip"
        )
    except (ClientError, BotoCoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Помилка збереження досьє в S3: {exc}",
        ) from exc

    dossier = Dossier(
        product_id=product.id,
        checklist_id=checklist.id,
        generated_by_id=current_user.id,
        coverage_percent=coverage.coverage_percent,
        s3_key=s3_key,
        sha256_hash=sha256_hash,
    )
    db.add(dossier)
    await db.flush()
    await log_action(
        db,
        user_id=current_user.id,
        action="dossier.generate",
        entity="dossier",
        entity_id=dossier.id,
        details={
            "protocol_id": protocol.id,
            "include_files": payload.include_files,
            "approved_evidences": len(approved_evidences),
            "approved_documents": len(approved_docs),
            "coverage_percent": coverage.coverage_percent,
            "sha256_hash": sha256_hash,
        },
    )
    await db.commit()
    await db.refresh(dossier)
    return dossier


@dossiers_router.get("/", response_model=list[DossierResponse])
async def list_dossiers(
    product_id: int | None = None,
    checklist_id: int | None = None,
    _: User = Depends(
        require_roles(UserRole.REVIEWER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    query = select(Dossier).order_by(Dossier.id)
    if product_id is not None:
        query = query.where(Dossier.product_id == product_id)
    if checklist_id is not None:
        query = query.where(Dossier.checklist_id == checklist_id)
    result = await db.execute(query)
    return result.scalars().all()


@dossiers_router.get("/{dossier_id}/download")
async def download_dossier(
    dossier_id: int,
    _: User = Depends(
        require_roles(UserRole.REVIEWER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    dossier = await db.get(Dossier, dossier_id)
    if not dossier:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Досьє не знайдено",
        )

    try:
        data = await asyncio.to_thread(storage_service.download_bytes, dossier.s3_key)
    except (ClientError, BotoCoreError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Помилка читання досьє з S3: {exc}",
        ) from exc

    actual_hash = storage_service.compute_sha256(data)
    if actual_hash != dossier.sha256_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Порушення цілісності досьє: SHA-256 не збігається (BR-2)",
        )

    filename = quote(f"proofbase_dossier_{dossier.id}.zip")
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "X-Dossier-SHA256": actual_hash,
        },
    )


@llm_router.post(
    "/", response_model=LLMReviewResponse, status_code=status.HTTP_201_CREATED
)
async def create_llm_review(
    payload: LLMReviewRequest,
    current_user: User = Depends(require_roles(UserRole.MANAGER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
):
    protocol = await db.get(TestProtocol, payload.protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол із вказаним protocol_id не знайдено",
        )

    product = await db.get(Product, protocol.product_id)
    checklist = await db.get(Checklist, protocol.checklist_id)
    coverage = await compute_protocol_coverage(protocol.id, db)

    measurements_res = await db.execute(
        select(Measurement)
        .where(Measurement.protocol_id == protocol.id)
        .order_by(Measurement.id)
    )
    measurements = measurements_res.scalars().all()

    out_of_limits = sum(1 for m in measurements if not m.is_within_limits)
    signed_count = sum(1 for m in measurements if m.is_signed)

    temp_range = _format_range(protocol.min_temp_c, protocol.max_temp_c, "°C")
    current_range = _format_range(protocol.min_current_a, protocol.max_current_a, "A")

    temp_violations = [
        f"#{m.id}: {m.temperature_c} °C (допустимо {temp_range})"
        for m in measurements
        if (protocol.min_temp_c is not None and m.temperature_c < protocol.min_temp_c)
        or (protocol.max_temp_c is not None and m.temperature_c > protocol.max_temp_c)
    ]
    current_violations = [
        f"#{m.id}: {m.current_a} A (допустимо {current_range})"
        for m in measurements
        if (protocol.min_current_a is not None and m.current_a < protocol.min_current_a)
        or (protocol.max_current_a is not None and m.current_a > protocol.max_current_a)
    ]

    context = {
        "product": {"name": product.name, "serial_number": product.serial_number},
        "checklist": {"title": checklist.title},
        "protocol": {
            "id": protocol.id,
            "title": protocol.title,
            "status": _as_str(protocol.status),
            "conditions": protocol.conditions,
            "limits": {
                "min_temp_c": protocol.min_temp_c,
                "max_temp_c": protocol.max_temp_c,
                "min_current_a": protocol.min_current_a,
                "max_current_a": protocol.max_current_a,
            },
        },
        "coverage": {
            "mandatory_percent": coverage.coverage_percent,
            "total_percent": coverage.total_coverage_percent,
            "missing_mandatory_codes": coverage.missing_mandatory_codes,
            "requirements": [
                {
                    "code": r.code,
                    "title": r.title,
                    "is_mandatory": r.is_mandatory,
                    "is_covered": r.is_covered,
                    "approved_evidences": r.approved_evidences,
                    "pending_evidences": r.pending_evidences,
                    "rejected_evidences": r.rejected_evidences,
                }
                for r in coverage.requirements
            ],
        },
        "measurements_summary": {
            "total": len(measurements),
            "signed": signed_count,
            "unsigned": len(measurements) - signed_count,
            "out_of_limits": out_of_limits,
            "max_temp_c": max((m.temperature_c for m in measurements), default=None),
            "max_current_a": max((m.current_a for m in measurements), default=None),
            "temp_out_of_limits": bool(temp_violations),
            "current_out_of_limits": bool(current_violations),
            "temp_violations": temp_violations,
            "current_violations": current_violations,
        },
    }

    prompt_text = build_audit_prompt(context)

    try:
        model_name, response_json, _ = await run_ollama_review(prompt_text)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Ollama повернула помилку {exc.response.status_code}: {exc.response.text}",
        ) from exc
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Локальний сервер Ollama недоступний: {exc}",
        ) from exc

    log = LLMReviewLog(
        protocol_id=protocol.id,
        checklist_id=protocol.checklist_id,
        requested_by_id=current_user.id,
        model_name=model_name,
        prompt_text=prompt_text,
        response_json=response_json,
    )
    db.add(log)
    await db.flush()
    await log_action(
        db,
        user_id=current_user.id,
        action="llm_review.create",
        entity="llm_review_log",
        entity_id=log.id,
        details={"protocol_id": protocol.id, "model_name": model_name},
    )
    await db.commit()
    await db.refresh(log)
    return _to_llm_response(log)


@llm_router.get("/", response_model=list[LLMReviewResponse])
async def list_llm_reviews(
    protocol_id: int | None = None,
    _: User = Depends(
        require_roles(UserRole.REVIEWER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    query = select(LLMReviewLog).order_by(LLMReviewLog.id.desc())
    if protocol_id is not None:
        query = query.where(LLMReviewLog.protocol_id == protocol_id)
    result = await db.execute(query)
    return [_to_llm_response(log) for log in result.scalars().all()]
