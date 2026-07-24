import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config.database import check_db_connection, close_db, init_db
from config.settings import get_settings
from exceptions import register_exception_handlers
from helpers import (
    get_agent_step_log_repository,
    get_auth_service,
    get_pipeline_run_repository,
    get_pipeline_service,
    get_tenant_repository,
    get_user_repository,
    get_voice_service,
)
from routes import routers

logger = logging.getLogger("leadforge")

# Dependency wiring owned by the app module (routes use these via helpers,
# which construct services with injected repositories — never ad hoc in routes).
dependency_wiring = {
    "get_user_repository": get_user_repository,
    "get_tenant_repository": get_tenant_repository,
    "get_pipeline_run_repository": get_pipeline_run_repository,
    "get_agent_step_log_repository": get_agent_step_log_repository,
    "get_auth_service": get_auth_service,
    "get_pipeline_service": get_pipeline_service,
    "get_voice_service": get_voice_service,
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.basicConfig(level=logging.INFO)
    await init_db()
    await check_db_connection()
    logger.info("Tortoise ORM connected successfully")
    yield
    await close_db()
    logger.info("Tortoise ORM connections closed")


app = FastAPI(title="LeadForge Backend", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        get_settings().FRONTEND_URL,
        # Vite auto-bumps to the next free port when 5173 is taken (e.g. a
        # second dev instance running alongside the main one).
        "http://localhost:5173",
        "http://localhost:5174",
        "http://localhost:5175",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for router in routers:
    app.include_router(router)

register_exception_handlers(app)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
