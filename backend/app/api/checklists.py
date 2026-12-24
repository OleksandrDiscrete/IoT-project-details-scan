from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.deps import get_current_user, require_roles
from app.models.product import Checklist, Requirement
from app.models.user import User, UserRole
from app.schemas.checklist import ChecklistCreate, ChecklistResponse
from app.services.audit_log import log_action

router = APIRouter(prefix="/checklists", tags=["Checklists"])


@router.post("/", response_model=ChecklistResponse, status_code=status.HTTP_201_CREATED)
async def create_checklist(
    payload: ChecklistCreate,
    current_user: User = Depends(
        require_roles(UserRole.ENGINEER, UserRole.MANAGER, UserRole.ADMIN)
    ),
    db: AsyncSession = Depends(get_db),
):
    checklist = Checklist(
        title=payload.title,
        description=payload.description,
        created_by_id=current_user.id,
        requirements=[Requirement(**req.model_dump()) for req in payload.requirements],
    )
    db.add(checklist)
    await db.flush()
    await log_action(
        db,
        user_id=current_user.id,
        action="checklist.create",
        entity="checklist",
        entity_id=checklist.id,
        details={
            "title": checklist.title,
            "requirements_count": len(payload.requirements),
        },
    )
    await db.commit()

    result = await db.execute(
        select(Checklist)
        .options(selectinload(Checklist.requirements))
        .where(Checklist.id == checklist.id)
    )
    return result.scalar_one()


@router.get("/", response_model=list[ChecklistResponse])
async def list_checklists(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Checklist)
        .options(selectinload(Checklist.requirements))
        .order_by(Checklist.id)
    )
    return result.scalars().all()
