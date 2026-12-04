"""Punkt wejścia aplikacji FastAPI."""

from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI

from app.api.audit_routes import router as audit_router
from app.api.auth_routes import router as auth_router
from app.api.config_routes import router as config_router
from app.api.media_routes import router as media_router
from app.api.stats_routes import router as stats_router
from app.config import settings
from app.crypto_retention.retention_job import (
    start_retention_scheduler,
    stop_retention_scheduler,
)
from app.database import Base, engine
from app.database import SessionLocal
from app.models import AuditLog, UserAccount
from app.auth.security import hash_password
from app.services.runtime import (
    ALL_ADMIN_SCOPES,
    FFmpegMediaProcessor,
    configure_media_processor,
)
from sqlalchemy import func, select


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Tworzy schemat tylko w development i uruchamia zadanie retencji."""
    configure_media_processor(FFmpegMediaProcessor())
    if settings.environment == "development":
        Base.metadata.create_all(bind=engine)
        with SessionLocal() as session:
            account_count = session.scalar(select(func.count(UserAccount.id))) or 0
            if account_count == 0:
                username = settings.default_admin_username.strip().casefold()
                password = settings.default_admin_password.get_secret_value()
                if username:
                    admin = UserAccount(
                        username=username,
                        password_hash=hash_password(password),
                        scopes=sorted(ALL_ADMIN_SCOPES),
                    )
                    session.add(admin)
                    session.flush()
                    session.add(
                        AuditLog(
                            action="auth.default_admin_created",
                            actor=str(admin.id),
                            target_type="UserAccount",
                            target_id=admin.id,
                            details={},
                        )
                    )
                    session.commit()
        scheduler = start_retention_scheduler()
    else:
        scheduler = None
    try:
        yield
    finally:
        if scheduler is not None and scheduler.running:
            stop_retention_scheduler()


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.include_router(auth_router, prefix="/api")
app.include_router(config_router, prefix="/api")
app.include_router(media_router, prefix="/api")
app.include_router(stats_router, prefix="/api")
app.include_router(audit_router, prefix="/api")


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    """Prosty endpoint żywotności procesu, bez ujawniania danych infrastruktury."""
    return {"status": "ok"}
