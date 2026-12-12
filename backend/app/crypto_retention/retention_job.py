"""Cykliczne usuwanie przeterminowanych plików i ich metadanych."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import (
    MAX_RETENTION_SECONDS,
    MIN_RETENTION_SECONDS,
    settings,
)
from app.database import SessionLocal
from app.models import AuditLog, MediaFile, MediaStatus, ProcessingDetail, ProcessingMetric

logger = logging.getLogger(__name__)
_scheduler: BackgroundScheduler | None = None


def _resolve_storage_path(storage_root: Path, storage_key: str) -> Path:
    """Ogranicza operacje plikowe do katalogu przechowywania mediów."""
    relative_path = Path(storage_key)
    if (
        not storage_key
        or relative_path.is_absolute()
        or not relative_path.parts
        or ".." in relative_path.parts
        or relative_path.parts[0].casefold() == ".retention-trash"
    ):
        raise ValueError("Niebezpieczny klucz ścieżki pliku.")

    root = storage_root.resolve()
    candidate = root / relative_path
    if candidate.is_symlink():
        raise ValueError("Ścieżka pliku nie może wskazywać na dowiązanie symboliczne.")

    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ValueError("Ścieżka pliku wychodzi poza katalog mediów.") from error
    return resolved


def expires_at(media_file: MediaFile) -> datetime:
    created_at = media_file.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return created_at + timedelta(seconds=media_file.retention_seconds)


def run_retention_job_once(
    session_factory: Callable[[], Session] = SessionLocal,
    storage_root: Path | None = None,
) -> int:
    """Usuwa przeterminowane pliki i rekordy; zwraca liczbę usuniętych rekordów."""
    root = (storage_root or settings.media_storage_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    oldest_candidate = now - timedelta(seconds=MIN_RETENTION_SECONDS)
    session = session_factory()
    deleted_count = 0

    try:
        candidates = session.scalars(
            select(MediaFile)
            .where(MediaFile.created_at <= oldest_candidate, MediaFile.status != MediaStatus.PROCESSING)
            .order_by(MediaFile.created_at)
        ).all()

        for media_file in candidates:
            if not (
                MIN_RETENTION_SECONDS
                <= media_file.retention_seconds
                <= MAX_RETENTION_SECONDS
            ):
                logger.error(
                    "Pominięto plik o nieprawidłowej retencji; media_id=%s",
                    media_file.id,
                )
                continue
            if expires_at(media_file) > now:
                continue

            try:
                claim = session.execute(
                    update(MediaFile).where(MediaFile.id == media_file.id, MediaFile.status != MediaStatus.PROCESSING)
                    .values(status=MediaStatus.EXPIRED)
                )
                if not claim.rowcount:
                    continue
                detail = session.get(ProcessingDetail, media_file.id)
                if detail is not None and detail.original_storage_key:
                    _resolve_storage_path(root, detail.original_storage_key).unlink(missing_ok=True)
                    detail.original_storage_key = ""
                    detail.original_filename = ""
                file_path = _resolve_storage_path(root, media_file.storage_key)
                file_present = file_path.exists()
                if file_present:
                    if not file_path.is_file():
                        raise OSError("Ścieżka wskazuje na obiekt niebędący plikiem.")
                    file_path.unlink()
            except ValueError as error:
                session.rollback()
                logger.error(
                    "Pominięto plik z nieprawidłową ścieżką; media_id=%s: %s",
                    media_file.id,
                    error,
                )
                continue
            except OSError:
                session.rollback()
                logger.exception(
                    "Nie udało się usunąć pliku; media_id=%s",
                    media_file.id,
                )
                continue

            session.add(
                AuditLog(
                    action="media_file.retention_deleted",
                    actor="retention_job",
                    target_type="MediaFile",
                    target_id=media_file.id,
                    details={
                        "retention_seconds": media_file.retention_seconds,
                        "storage_file_present": file_present,
                    },
                )
            )
            if detail is None:
                session.execute(delete(ProcessingMetric).where(ProcessingMetric.media_file_id == media_file.id))
            session.delete(media_file)
            try:
                session.commit()
            except SQLAlchemyError:
                session.rollback()
                logger.exception(
                    "Nie udało się zapisać audytu retencji; media_id=%s",
                    media_file.id,
                )
                raise
            deleted_count += 1

    finally:
        session.close()

    return deleted_count


def start_retention_scheduler() -> BackgroundScheduler:
    """Uruchamia scheduler; funkcję wywołać tylko w jednym workerze aplikacji."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return _scheduler

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_retention_job_once,
        trigger="interval",
        seconds=settings.retention_scan_interval_seconds,
        id="media_retention",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    _scheduler = scheduler
    return scheduler


def stop_retention_scheduler() -> None:
    """Zatrzymuje scheduler przy zamykaniu aplikacji."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=True)
    _scheduler = None
