"""Punkt wejścia aplikacji FastAPI."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.ai.vision import ReporterPhotoExtractor
from app.api.audit_routes import router as audit_router
from app.api.auth_routes import router as auth_router
from app.api.config_routes import router as config_router
from app.api.media_routes import router as media_router
from app.api.stats_routes import router as stats_router
from app.auth.security import hash_password
from app.auth.totp import seal_totp
from app.config import settings
from app.crypto_retention.media_cipher import MAGIC, seal_media
from app.crypto_retention.retention_job import (
    _resolve_storage_path,
    start_retention_scheduler,
    stop_retention_scheduler,
)
from app.database import Base, SessionLocal, engine
from app.media.reporter_id import FileConsentVerifier, ReporterIdentityRegistry
from app.models import AuditLog, MediaFile, MediaStatus, UserAccount
from app.services.runtime import (
    ALL_ADMIN_SCOPES,
    FFmpegMediaProcessor,
    configure_consent_verifier,
    configure_media_processor,
    configure_reporter_registry,
)

logger = logging.getLogger(__name__)


def prepare_database() -> None:
    if settings.database_url.startswith("sqlite:///"):
        Path(settings.database_url.removeprefix("sqlite:///")).parent.mkdir(
            parents=True, exist_ok=True
        )
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as session:
        session.execute(
            update(MediaFile)
            .where(MediaFile.status == MediaStatus.PROCESSING)
            .values(status=MediaStatus.FAILED)
        )
        for media_id, key in session.execute(
            select(MediaFile.id, MediaFile.storage_key)
        ):
            try:
                path = _resolve_storage_path(settings.media_storage_root, key)
                if not path.is_file():
                    continue
                with path.open("rb") as source:
                    protected = source.read(len(MAGIC)) == MAGIC
                if not protected:
                    seal_media(path, path, key)
            except (ValueError, OSError):
                logger.warning(
                    "Nie udało się zaszyfrować wcześniejszego zasobu %s.", media_id
                )

        password, secret = (
            settings.default_admin_password,
            settings.default_admin_totp_secret,
        )
        if (
            settings.environment == "development"
            and password
            and secret
            and not session.scalar(select(func.count(UserAccount.id)))
        ):
            user_id = uuid4()
            session.add(
                UserAccount(
                    id=user_id,
                    username=settings.default_admin_username.strip().casefold(),
                    password_hash=hash_password(password.get_secret_value()),
                    totp_secret_ciphertext=seal_totp(
                        secret.get_secret_value(), user_id
                    ),
                    scopes=sorted(ALL_ADMIN_SCOPES),
                )
            )
            session.add(
                AuditLog(
                    action="auth.default_admin_created",
                    actor=str(user_id),
                    target_type="UserAccount",
                    target_id=user_id,
                )
            )
        session.commit()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_media_processor(FFmpegMediaProcessor())
    configure_reporter_registry(
        ReporterIdentityRegistry(ReporterPhotoExtractor(), similarity_threshold=0.58)
    )
    configure_consent_verifier(
        FileConsentVerifier(settings.reporter_consents_path)
        if settings.reporter_consents_path
        else None
    )
    if settings.environment != "test":
        prepare_database()
        start_retention_scheduler()
    try:
        yield
    finally:
        stop_retention_scheduler()


app = FastAPI(title=settings.app_name, lifespan=lifespan)
for router in (auth_router, config_router, media_router, stats_router, audit_router):
    app.include_router(router, prefix="/api")


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}
