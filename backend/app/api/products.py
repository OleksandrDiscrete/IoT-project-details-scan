from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.product import ProductCreate, ProductResponse
from app.services.audit_log import log_action

router = APIRouter(prefix="/products", tags=["Products"])


@router.post("/", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
async def create_product(
    payload: ProductCreate,
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    existing = await db.execute(
        select(Product).where(
            (Product.serial_number == payload.serial_number)
            | (Product.qr_code == payload.qr_code)
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Виріб із таким серійним номером або QR-кодом уже існує",
        )

    product = Product(**payload.model_dump())
    db.add(product)
    await db.flush()
    await log_action(
        db,
        user_id=current_user.id,
        action="product.create",
        entity="product",
        entity_id=product.id,
        details={
            "serial_number": product.serial_number,
            "qr_code": product.qr_code,
            "name": product.name,
        },
    )
    await db.commit()
    await db.refresh(product)
    return product


@router.get("/", response_model=list[ProductResponse])
async def list_products(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Product).order_by(Product.id))
    return result.scalars().all()


@router.get("/by-qr/{qr_code}", response_model=ProductResponse)
async def get_product_by_qr(
    qr_code: str,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Product).where(Product.qr_code == qr_code))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Виріб за вказаним QR-кодом не знайдено",
        )
    return product
