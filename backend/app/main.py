import httpx
from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.api.products import router as products_router
from app.api.users import router as users_router
from app.api.checklists import router as checklists_router
from app.api.protocols import router as protocols_router
from app.api.evidences import router as evidences_router
from app.api.documents import approvals_router, documents_router
from app.api.audit import dossiers_router, llm_router
from app.api.auth import router as auth_router
from app.api.admin import router as admin_router

app = FastAPI(
    title="ProofBase API",
    description="Система ведення доказової бази випробувань електронних виробів",
    version="0.1.0",
)

app.include_router(products_router, prefix="/api/v1")
app.include_router(users_router, prefix="/api/v1")
app.include_router(checklists_router, prefix="/api/v1")
app.include_router(protocols_router, prefix="/api/v1")
app.include_router(evidences_router, prefix="/api/v1")
app.include_router(documents_router, prefix="/api/v1")
app.include_router(approvals_router, prefix="/api/v1")
app.include_router(dossiers_router, prefix="/api/v1")
app.include_router(llm_router, prefix="/api/v1")
app.include_router(auth_router, prefix="/api/v1")
app.include_router(admin_router, prefix="/api/v1")

@app.get("/health", tags=["System"])
async def health_check(db: AsyncSession = Depends(get_db)):
    await db.execute(text("SELECT 1"))

    ollama_status = "offline"
    loaded_models: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(f"{settings.OLLAMA_BASE_URL}/api/tags")
            if response.status_code == 200:
                ollama_status = "online"
                data = response.json()
                loaded_models = [m["name"] for m in data.get("models", [])]
    except httpx.RequestError:
        ollama_status = "unreachable"

    return {
        "status": "ok",
        "database": "connected",
        "ollama": ollama_status,
        "configured_model": settings.OLLAMA_MODEL,
        "available_models": loaded_models,
    }
