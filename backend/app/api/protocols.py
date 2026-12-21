from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.product import Checklist, Product
from app.models.protocol import Measurement, ProtocolStatus, TestProtocol
from app.models.user import User
from app.schemas.protocol import (
    MeasurementCreate,
    MeasurementResponse,
    MeasurementSignRequest,
    MeasurementUpdate,
    ProtocolCreate,
    ProtocolResponse,
    ProtocolStatusUpdate,
)

router = APIRouter(prefix="/protocols", tags=["Protocols & Measurements"])

# Дозволені переходи життєвого циклу протоколу
ALLOWED_STATUS_TRANSITIONS: dict[ProtocolStatus, set[ProtocolStatus]] = {
    ProtocolStatus.DRAFT: {ProtocolStatus.IN_PROGRESS},
    ProtocolStatus.IN_PROGRESS: {ProtocolStatus.IN_REVIEW},
    ProtocolStatus.IN_REVIEW: {ProtocolStatus.APPROVED, ProtocolStatus.RETURNED},
    ProtocolStatus.RETURNED: {ProtocolStatus.IN_PROGRESS},
    ProtocolStatus.APPROVED: {ProtocolStatus.ARCHIVED},
    ProtocolStatus.ARCHIVED: set(),
}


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


@router.post("/", response_model=ProtocolResponse, status_code=status.HTTP_201_CREATED)
async def create_protocol(payload: ProtocolCreate, db: AsyncSession = Depends(get_db)):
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
    if not await db.get(User, payload.executor_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача із вказаним executor_id не знайдено",
        )

    protocol = TestProtocol(**payload.model_dump())
    db.add(protocol)
    await db.commit()
    await db.refresh(protocol)
    return protocol


@router.get("/", response_model=list[ProtocolResponse])
async def list_protocols(
    product_id: int | None = None,
    status_filter: ProtocolStatus | None = Query(default=None, alias="status"),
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
async def get_protocol(protocol_id: int, db: AsyncSession = Depends(get_db)):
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

    protocol.status = payload.status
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
    db: AsyncSession = Depends(get_db),
):
    protocol = await db.get(TestProtocol, protocol_id)
    if not protocol:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Протокол не знайдено",
        )
    if payload.signed_by_id is not None and not await db.get(User, payload.signed_by_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача із вказаним signed_by_id не знайдено",
        )

    measurement = Measurement(
        protocol_id=protocol.id,
        device_id=payload.device_id,
        temperature_c=payload.temperature_c,
        current_a=payload.current_a,
        is_within_limits=check_limits(
            protocol, payload.temperature_c, payload.current_a
        ),
        is_signed=payload.is_signed,
        signed_by_id=payload.signed_by_id,
        signed_at=datetime.now(timezone.utc) if payload.is_signed else None,
        measured_at=ensure_utc(payload.measured_at),
    )
    db.add(measurement)
    await db.commit()
    await db.refresh(measurement)
    return measurement


@router.get(
    "/{protocol_id}/measurements",
    response_model=list[MeasurementResponse],
)
async def list_measurements(protocol_id: int, db: AsyncSession = Depends(get_db)):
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

    # Правило BR-3: підписане вимірювання редагувати заборонено
    if measurement.is_signed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Підписане вимірювання редагувати заборонено (BR-3)",
        )

    protocol = await db.get(TestProtocol, protocol_id)
    if payload.temperature_c is not None:
        measurement.temperature_c = payload.temperature_c
    if payload.current_a is not None:
        measurement.current_a = payload.current_a

    measurement.is_within_limits = check_limits(
        protocol, measurement.temperature_c, measurement.current_a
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
    payload: MeasurementSignRequest,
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
    if not await db.get(User, payload.signed_by_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача із вказаним signed_by_id не знайдено",
        )

    measurement.is_signed = True
    measurement.signed_by_id = payload.signed_by_id
    measurement.signed_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(measurement)
    return measurement
