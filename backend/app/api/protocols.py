from datetime import datetime, timezone
from enum import Enum
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.models.product import Checklist, Product, Requirement
from app.models.protocol import (
    Evidence,
    EvidenceStatus,
    Measurement,
    ProtocolStatus,
    TestProtocol,
)
from app.models.user import User, UserRole
from app.schemas.protocol import (
    MeasurementCreate,
    MeasurementResponse,
    MeasurementUpdate,
    ProtocolCreate,
    ProtocolResponse,
    ProtocolStatusUpdate,
)
from app.services.audit_log import log_action

router = APIRouter(prefix="/protocols", tags=["Protocols & Measurements"])

ALLOWED_STATUS_TRANSITIONS: dict[ProtocolStatus, set[ProtocolStatus]] = {
    ProtocolStatus.DRAFT: {ProtocolStatus.IN_PROGRESS},
    ProtocolStatus.IN_PROGRESS: {ProtocolStatus.IN_REVIEW},
    ProtocolStatus.IN_REVIEW: {ProtocolStatus.APPROVED, ProtocolStatus.RETURNED},
    ProtocolStatus.RETURNED: {ProtocolStatus.IN_PROGRESS},
    ProtocolStatus.APPROVED: {ProtocolStatus.ARCHIVED},
    ProtocolStatus.ARCHIVED: set(),
}

STATUS_TRANSITION_ROLES: dict[ProtocolStatus, set[str]] = {
    ProtocolStatus.IN_PROGRESS: {
        UserRole.ENGINEER.value,
        UserRole.MANAGER.value,
        UserRole.ADMIN.value,
    },
    ProtocolStatus.IN_REVIEW: {
        UserRole.ENGINEER.value,
        UserRole.MANAGER.value,
        UserRole.ADMIN.value,
    },
    ProtocolStatus.APPROVED: {
        UserRole.REVIEWER.value,
        UserRole.MANAGER.value,
        UserRole.ADMIN.value,
    },
    ProtocolStatus.RETURNED: {
        UserRole.REVIEWER.value,
        UserRole.MANAGER.value,
        UserRole.ADMIN.value,
    },
    ProtocolStatus.ARCHIVED: {
        UserRole.MANAGER.value,
        UserRole.ADMIN.value,
    },
}

EDITABLE_PROTOCOL_STATUSES = {
    ProtocolStatus.DRAFT,
    ProtocolStatus.IN_PROGRESS,
    ProtocolStatus.RETURNED,
}


def _as_str(value: Any) -> str:
    return value.value if isinstance(value, Enum) else str(value)


def check_limits(
    protocol: TestProtocol, temperature_c: float, current_a: float
) -> bool:
    if protocol.min_temp_c is not None and temperature_c < protocol.min_temp_c:
        return False
    if protocol.max_temp_c is not None and temperature_c > protocol.max_temp_c:
        return False
    if protocol.min_current_a is not None and current_a < protocol.min_current_a:
        return False
    if protocol.max_current_a is not None and current_a > protocol.max_current_a:
        return False
    return True


def ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def _missing_mandatory_codes(
    protocol: TestProtocol, db: AsyncSession
) -> list[str]:
    req_res = await db.execute(
        select(Requirement)
        .where(
            Requirement.checklist_id == protocol.checklist_id,
            Requirement.is_mandatory.is_(True),
        )
        .order_by(Requirement.id)
    )
    mandatory_reqs = req_res.scalars().all()
    if not mandatory_reqs:
        return []

    ev_res = await db.execute(
        select(Evidence).where(Evidence.protocol_id == protocol.id)
    )
    all_evs = ev_res.scalars().all()
    superseded_ids = {
        ev.replaces_evidence_id
        for ev in all_evs
        if ev.replaces_evidence_id is not None
    }
    approved_req_ids = {
        ev.requirement_id
        for ev in all_evs
        if ev.id not in superseded_ids and ev.status == EvidenceStatus.APPROVED
    }
    return [req.code for req in mandatory_reqs if req.id not in approved_req_ids]


@router.post("/", response_model=ProtocolResponse, status_code=status.HTTP_201_CREATED)
async def create_protocol(
    payload: ProtocolCreate,
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    if not await db.get(Product, payload.product_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Виріб із вказаним product_id не знайдено",
        )
    if not await db.get(Checklist, payload.checklist_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Контрольний перелік із вказаним checklist_id не знайдено",
        )

    protocol = TestProtocol(**payload.model_dump(), executor_id=current_user.id)
    db.add(protocol)
    await db.flush()
    await log_action(
        db,
        user_id=current_user.id,
        action="protocol.create",
        entity="test_protocol",
        entity_id=protocol.id,
        details={
            "product_id": protocol.product_id,
            "checklist_id": protocol.checklist_id,
            "title": protocol.title,
        },
    )
    await db.commit()
    await db.refresh(protocol)
    return protocol


@router.get("/", response_model=list[ProtocolResponse])
async def list_protocols(
    product_id: int | None = None,
    status_filter: ProtocolStatus | None = Query(default=None, alias="status"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(TestProtocol).order_by(TestProtocol.id)
    if product_id is not None:
        query = query.where(TestProtocol.product_id == product_id)
    if status_filter is not None:
        query = query.where(TestProtocol.status == status_filter)
    result = await db.execute(query)
    return result.scalars().all()


@router.get("/{protocol_id}", response_model=ProtocolResponse)
async def get_protocol(
    protocol_id: int,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    protocol = await db.get(TestProtocol, protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол не знайдено",
        )
    return protocol


@router.patch("/{protocol_id}/status", response_model=ProtocolResponse)
async def update_protocol_status(
    protocol_id: int,
    payload: ProtocolStatusUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    protocol = await db.get(TestProtocol, protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол не знайдено",
        )

    current_status = ProtocolStatus(protocol.status)
    allowed = ALLOWED_STATUS_TRANSITIONS[current_status]
    if payload.status not in allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Перехід '{current_status}' → '{payload.status}' заборонено. "
                f"Дозволені: {sorted(s.value for s in allowed) or 'немає'}"
            ),
        )

    allowed_roles = STATUS_TRANSITION_ROLES.get(payload.status, set())
    if _as_str(current_user.role) not in allowed_roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Недостатньо прав для переходу в '{payload.status.value}'. "
                f"Потрібна роль: {', '.join(sorted(allowed_roles))}"
            ),
        )

    # BR-6: заборонено затверджувати протокол без 100% покриття обов'язкових вимог
    if payload.status == ProtocolStatus.APPROVED:
        missing = await _missing_mandatory_codes(protocol, db)
        if missing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Неможливо затвердити протокол: не закрито обов'язкові вимоги "
                    f"({', '.join(missing)}) (BR-6)"
                ),
            )

    protocol.status = payload.status
    await log_action(
        db,
        user_id=current_user.id,
        action="protocol.status_change",
        entity="test_protocol",
        entity_id=protocol.id,
        details={
            "from_status": _as_str(current_status),
            "to_status": _as_str(payload.status),
        },
    )
    await db.commit()
    await db.refresh(protocol)
    return protocol


@router.post(
    "/{protocol_id}/measurements",
    response_model=MeasurementResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_measurement(
    protocol_id: int,
    payload: MeasurementCreate,
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    protocol = await db.get(TestProtocol, protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол не знайдено",
        )
    if ProtocolStatus(protocol.status) not in EDITABLE_PROTOCOL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Додавати вимірювання в статусі '{protocol.status}' заборонено "
                "(дозволено: draft, in_progress, returned)"
            ),
        )

    measurement = Measurement(
        protocol_id=protocol.id,
        device_id=payload.device_id,
        temperature_c=payload.temperature_c,
        current_a=payload.current_a,
        is_within_limits=check_limits(
            protocol, payload.temperature_c, payload.current_a
        ),
        is_signed=False,
        signed_by_id=None,
        signed_at=None,
        measured_at=ensure_utc(payload.measured_at),
    )
    db.add(measurement)
    await db.flush()
    await log_action(
        db,
        user_id=current_user.id,
        action="measurement.create",
        entity="measurement",
        entity_id=measurement.id,
        details={
            "protocol_id": protocol.id,
            "device_id": measurement.device_id,
            "temperature_c": measurement.temperature_c,
            "current_a": measurement.current_a,
            "is_within_limits": measurement.is_within_limits,
        },
    )
    await db.commit()
    await db.refresh(measurement)
    return measurement


@router.get(
    "/{protocol_id}/measurements",
    response_model=list[MeasurementResponse],
)
async def list_measurements(
    protocol_id: int,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not await db.get(TestProtocol, protocol_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол не знайдено",
        )
    result = await db.execute(
        select(Measurement)
        .where(Measurement.protocol_id == protocol_id)
        .order_by(Measurement.measured_at, Measurement.id)
    )
    return result.scalars().all()


@router.patch(
    "/{protocol_id}/measurements/{measurement_id}",
    response_model=MeasurementResponse,
)
async def update_measurement(
    protocol_id: int,
    measurement_id: int,
    payload: MeasurementUpdate,
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Measurement).where(
            Measurement.id == measurement_id,
            Measurement.protocol_id == protocol_id,
        )
    )
    measurement = result.scalar_one_or_none()
    if not measurement:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Вимірювання для цього протоколу не знайдено",
        )

    if measurement.is_signed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Підписане вимірювання редагувати заборонено (BR-3)",
        )

    protocol = await db.get(TestProtocol, protocol_id)
    if ProtocolStatus(protocol.status) not in EDITABLE_PROTOCOL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Редагувати вимірювання в статусі '{protocol.status}' заборонено",
        )

    changes: dict[str, dict[str, float]] = {}
    if payload.temperature_c is not None:
        if payload.temperature_c != measurement.temperature_c:
            changes["temperature_c"] = {
                "from": measurement.temperature_c,
                "to": payload.temperature_c,
            }
        measurement.temperature_c = payload.temperature_c
    if payload.current_a is not None:
        if payload.current_a != measurement.current_a:
            changes["current_a"] = {
                "from": measurement.current_a,
                "to": payload.current_a,
            }
        measurement.current_a = payload.current_a

    measurement.is_within_limits = check_limits(
        protocol, measurement.temperature_c, measurement.current_a
    )
    await log_action(
        db,
        user_id=current_user.id,
        action="measurement.update",
        entity="measurement",
        entity_id=measurement.id,
        details={
            "protocol_id": protocol.id,
            "changes": changes,
            "is_within_limits": measurement.is_within_limits,
        },
    )
    await db.commit()
    await db.refresh(measurement)
    return measurement


@router.post(
    "/{protocol_id}/measurements/{measurement_id}/sign",
    response_model=MeasurementResponse,
)
async def sign_measurement(
    protocol_id: int,
    measurement_id: int,
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Measurement).where(
            Measurement.id == measurement_id,
            Measurement.protocol_id == protocol_id,
        )
    )
    measurement = result.scalar_one_or_none()
    if not measurement:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Вимірювання для цього протоколу не знайдено",
        )
    if measurement.is_signed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Це вимірювання вже підписано",
        )

    protocol = await db.get(TestProtocol, protocol_id)
    if ProtocolStatus(protocol.status) not in EDITABLE_PROTOCOL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Підписувати вимірювання в статусі '{protocol.status}' заборонено",
        )

    measurement.is_signed = True
    measurement.signed_by_id = current_user.id
    measurement.signed_at = datetime.now(timezone.utc)
    await log_action(
        db,
        user_id=current_user.id,
        action="measurement.sign",
        entity="measurement",
        entity_id=measurement.id,
        details={
            "protocol_id": protocol.id,
            "device_id": measurement.device_id,
            "is_within_limits": measurement.is_within_limits,
        },
    )
    await db.commit()
    await db.refresh(measurement)
    return measurement
