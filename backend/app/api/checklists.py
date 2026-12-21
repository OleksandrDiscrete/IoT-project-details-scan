from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.models.product import Checklist, Requirement
from app.models.user import User
from app.schemas.checklist import ChecklistCreate, ChecklistResponse

router = APIRouter(prefix="/checklists", tags=["Checklists"])


@router.post("/", response_model=ChecklistResponse, status_code=status.HTTP_201_CREATED)
async def create_checklist(payload: ChecklistCreate, db: AsyncSession = Depends(get_db)):
    user_result = await db.execute(select(User).where(User.id == payload.created_by_id))
    if not user_result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Користувача з вказаним created_by_id не знайдено",
        )

    checklist = Checklist(
        title=payload.title,
        description=payload.description,
        created_by_id=payload.created_by_id,
        requirements=[Requirement(**req.model_dump()) for req in payload.requirements],
    )
    db.add(checklist)
    await db.commit()

    # Завантажуємо створений чекліст разом із вимогами для відповіді API
    result = await db.execute(
        select(Checklist)
        .options(selectinload(Checklist.requirements))
        .where(Checklist.id == checklist.id)
    )
    return result.scalar_one()


@router.get("/", response_model=list[ChecklistResponse])
async def list_checklists(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Checklist)
        .options(selectinload(Checklist.requirements))
        .order_by(Checklist.id)
    )
    return result.scalars().all()
