"""Endpointy plików, strumieni, reportera, wyników i odwracalnych regionów."""

import logging
import math
import mimetypes
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai.pipeline import ProcessingConfig
from app.ai.face_tracker import AIResourceUnavailable
from app.auth.dependencies import require_scopes
from app.auth.security import AuthenticatedPrincipal
from app.config import settings
from app.crypto_retention.cipher import CiphertextError, decrypt_fragment
from app.database import get_db
from app.media.loader import (
    MediaLoadError,
    MediaToolUnavailable,
    MediaValidationError,
    load_file,
    validate_rtsp_url,
)
from app.models import (
    AuditLog,
    ConfigRule,
    MediaFile,
    MediaStatus,
    ProcessingMetric,
    PseudonymizationCategory,
)
from app.services.runtime import (
    clear_media_progress,
    get_consent_verifier,
    get_media_progress,
    MediaProcessingOutcome,
    get_media_processor,
    get_reporter_registry,
    set_media_progress,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/media", tags=["media"])
DbSession = Annotated[Session, Depends(get_db)]


class MediaResponse(BaseModel):
    """Publiczny widok pliku bez ścieżki wewnętrznej."""

    id: UUID
    original_filename: str
    content_type: str
    file_size_bytes: int
    duration_seconds: int | None
    status: MediaStatus
    created_at: str


class RTSPProcessRequest(BaseModel):
    """Żądanie przetworzenia dozwolonego źródła RTSP."""

    url: str = Field(min_length=1, max_length=2048)
    language: Literal["pl", "en"] = "pl"


class RestoreRegionRequest(BaseModel):
    """Identyfikacja konkretnego szyfrogramu w zapisanym manifeście."""

    category: Literal["FACE", "TXT", "VOICE"]
    ciphertext: str = Field(min_length=1, max_length=2_000_000)


class ProcessResponse(BaseModel):
    """Wynikowy plik i skrócone metryki przebiegu."""

    media: MediaResponse
    removed_words: int
    bytes_processed: int
    processing_seconds: float


class ProcessingProgressResponse(BaseModel):
    """Aktualny etap i procentowe wykonanie przetwarzania."""

    percent: int
    stage: str
    status: MediaStatus


class ReporterRegistrationResponse(BaseModel):
    """Jawna informacja, że wzorce reportera nie są trwałe."""

    reporter_id: str
    persistence: Literal["process-memory"] = "process-memory"


def _owner_id(principal: AuthenticatedPrincipal) -> UUID:
    try:
        return UUID(principal.subject)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nieprawidłowa tożsamość w tokenie.",
        ) from error


def _require_media_access(
    media: MediaFile,
    principal: AuthenticatedPrincipal,
) -> None:
    owner_id = _owner_id(principal)
    if media.owner_id == owner_id:
        return
    if not principal.has_scope("media:read:any"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nie znaleziono pliku.",
        )


def _storage_path(storage_key: str) -> Path:
    relative = Path(storage_key)
    if (
        not storage_key
        or relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
    ):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Nieprawidłowa ścieżka przechowywania.",
        )
    root = settings.media_storage_root.resolve()
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Ścieżka wychodzi poza magazyn mediów.",
        ) from error
    return path


def _active_processing_config(
    session: Session,
    language: Literal["pl", "en"],
) -> tuple[ProcessingConfig, int]:
    rules = session.scalars(
        select(ConfigRule).where(ConfigRule.enabled.is_(True))
    ).all()
    if not rules:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Najpierw skonfiguruj co najmniej jedną aktywną regułę.",
        )
    categories = frozenset(rule.category for rule in rules)
    retention = min(rule.retention_seconds for rule in rules)
    return ProcessingConfig(enabled_categories=categories, language=language), retention


def _validate_outcome(
    outcome: MediaProcessingOutcome,
) -> tuple[Path, str, list[dict[str, str]]]:
    if (
        outcome.bytes_processed < 0
        or outcome.removed_words < 0
        or not math.isfinite(outcome.processing_seconds)
        or outcome.processing_seconds < 0
    ):
        raise ValueError("Procesor zwrócił nieprawidłowe metryki.")
    root = settings.media_storage_root.resolve()
    output_path = outcome.output_path.resolve()
    try:
        relative = output_path.relative_to(root)
    except ValueError as error:
        raise ValueError("Wynik musi znajdować się w magazynie mediów.") from error
    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise ValueError("Procesor nie utworzył pliku wynikowego.")
    if output_path.stat().st_size > settings.max_upload_size_bytes:
        raise ValueError("Plik wynikowy przekracza dozwolony rozmiar.")
    if output_path.suffix.casefold() not in {".mp4", ".mov", ".mp3"}:
        raise ValueError("Procesor zwrócił nieobsługiwany format pliku.")
    if not relative.parts:
        raise ValueError("Nieprawidłowa ścieżka wyniku.")
    if len(outcome.reversible_manifest) > 10_000:
        raise ValueError("Manifest przekracza dozwoloną liczbę fragmentów.")

    sanitized_manifest: list[dict[str, str]] = []
    manifest_size = 0
    for item in outcome.reversible_manifest:
        category = item.get("category")
        ciphertext = item.get("ciphertext")
        associated_data = item.get("associated_data")
        if (
            category not in {"FACE", "TXT", "VOICE"}
            or not isinstance(ciphertext, str)
            or not ciphertext
            or not isinstance(associated_data, str)
        ):
            raise ValueError("Procesor zwrócił nieprawidłowy manifest.")
        manifest_size += len(ciphertext) + len(associated_data)
        if manifest_size > 32_000_000:
            raise ValueError("Manifest przekracza dozwolony rozmiar.")
        sanitized_manifest.append(
            {
                "category": category,
                "ciphertext": ciphertext,
                "associated_data": associated_data,
            }
        )
    return output_path, str(relative), sanitized_manifest


def _save_outcome(
    session: Session,
    outcome: MediaProcessingOutcome,
    *,
    owner_id: UUID,
    source: MediaFile | None,
    retention_seconds: int,
) -> MediaFile:
    output_path, storage_key, reversible_manifest = _validate_outcome(outcome)
    if source is not None and output_path == _storage_path(source.storage_key):
        raise ValueError("Plik wynikowy nie może nadpisać źródła.")
    suffix = output_path.suffix.casefold()
    original_name = (
        f"pseudonymized-{source.original_filename}"
        if source is not None
        else f"pseudonymized-{uuid4().hex}{suffix}"
    )
    media = MediaFile(
        owner_id=owner_id,
        original_filename=original_name[:255],
        storage_key=storage_key,
        content_type=mimetypes.guess_type(output_path.name)[0]
        or "application/octet-stream",
        file_size_bytes=output_path.stat().st_size,
        duration_seconds=source.duration_seconds if source is not None else None,
        width_px=source.width_px if source is not None else None,
        height_px=source.height_px if source is not None else None,
        retention_seconds=retention_seconds,
        status=MediaStatus.COMPLETED,
    )
    session.add(media)
    session.flush()
    session.add(
        ProcessingMetric(
            media_file_id=media.id,
            owner_id=owner_id,
            bytes_processed=outcome.bytes_processed,
            removed_words=outcome.removed_words,
            processing_seconds=outcome.processing_seconds,
            reversible_manifest=reversible_manifest,
        )
    )
    session.add(
        AuditLog(
            action="media.processing_completed",
            actor=str(owner_id),
            target_type="MediaFile",
            target_id=media.id,
            details={
                "bytes_processed": outcome.bytes_processed,
                "removed_words": outcome.removed_words,
            },
        )
    )
    if source is not None:
        source.status = MediaStatus.COMPLETED
    session.commit()
    session.refresh(media)
    return media


def _media_response(media: MediaFile) -> MediaResponse:
    return MediaResponse(
        id=media.id,
        original_filename=media.original_filename,
        content_type=media.content_type,
        file_size_bytes=media.file_size_bytes,
        duration_seconds=media.duration_seconds,
        status=media.status,
        created_at=media.created_at.isoformat(),
    )


@router.post("/upload", response_model=MediaResponse, status_code=201)
def upload_media(
    session: DbSession,
    file: UploadFile = File(...),
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:write")),
) -> MediaResponse:
    """Wgrywa i waliduje plik przed zapisaniem jego metadanych."""
    filename = Path(file.filename or "").name
    suffix = Path(filename).suffix.casefold()
    supported = {
        f".{extension.casefold().lstrip('.')}"
        for extension in settings.supported_file_extensions
    }
    if not filename or suffix not in supported:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Obsługiwane formaty wejściowe to MP4, MOV i MP3.",
        )

    owner_id = _owner_id(principal)
    root = settings.media_storage_root.resolve()
    uploads = root / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    storage_key = f"uploads/{uuid4().hex}{suffix}"
    destination = _storage_path(storage_key)
    file_size = 0
    try:
        with destination.open("xb") as output:
            while chunk := file.file.read(1024 * 1024):
                file_size += len(chunk)
                if file_size > settings.max_upload_size_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="Plik przekracza dozwolony rozmiar.",
                    )
                output.write(chunk)
        if file_size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Przesłany plik jest pusty.",
            )
        info = load_file(destination)
    except HTTPException:
        destination.unlink(missing_ok=True)
        raise
    except MediaToolUnavailable as error:
        destination.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FFprobe nie jest dostępny na serwerze.",
        ) from error
    except MediaValidationError as error:
        destination.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from error
    except MediaLoadError as error:
        destination.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from error
    except OSError as error:
        destination.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Nie można zapisać przesłanego pliku.",
        ) from error
    finally:
        file.file.close()

    media = MediaFile(
        owner_id=owner_id,
        original_filename=filename[:255],
        storage_key=storage_key,
        content_type=file.content_type or "application/octet-stream",
        file_size_bytes=file_size,
        duration_seconds=(
            int(info.duration_seconds) if info.duration_seconds is not None else None
        ),
        width_px=info.width,
        height_px=info.height,
        status=MediaStatus.UPLOADED,
    )
    session.add(media)
    session.add(
        AuditLog(
            action="media.uploaded",
            actor=str(owner_id),
            target_type="MediaFile",
            target_id=media.id,
            details={"file_size_bytes": file_size},
        )
    )
    try:
        session.commit()
        session.refresh(media)
    except SQLAlchemyError as error:
        session.rollback()
        destination.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać metadanych pliku.",
        ) from error
    return _media_response(media)


@router.post("/rtsp-process", response_model=ProcessResponse)
def process_rtsp(
    request: RTSPProcessRequest,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:write")),
) -> ProcessResponse:
    """Przetwarza dozwolony strumień RTSP bez utrwalania jego adresu."""
    try:
        source = validate_rtsp_url(request.url)
    except MediaValidationError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from error

    processor = get_media_processor()
    if processor is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie skonfigurowano implementacji potoku AI.",
        )
    config, retention = _active_processing_config(session, request.language)
    try:
        outcome = processor.process_rtsp(
            source.url,
            config=config,
            max_duration_seconds=settings.max_media_duration_seconds,
        )
        output = _save_outcome(
            session,
            outcome,
            owner_id=_owner_id(principal),
            source=None,
            retention_seconds=retention,
        )
    except HTTPException:
        raise
    except AIResourceUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(error),
        ) from error
    except Exception as error:
        session.rollback()
        logger.exception("Przetwarzanie RTSP nie powiodło się; host=%s", source.host)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Przetwarzanie strumienia RTSP nie powiodło się.",
        ) from error
    return ProcessResponse(
        media=_media_response(output),
        removed_words=outcome.removed_words,
        bytes_processed=outcome.bytes_processed,
        processing_seconds=outcome.processing_seconds,
    )


@router.post(
    "/reporters/{reporter_id}/reference",
    response_model=ReporterRegistrationResponse,
    status_code=201,
)
def register_reporter_reference(
    reporter_id: str,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("reporter:write")),
    file: UploadFile = File(...),
    consent_record_id: str = Form(min_length=1, max_length=255),
) -> ReporterRegistrationResponse:
    """Rejestruje wzorzec twarzy po potwierdzeniu zgody; oryginalnego zdjęcia nie zapisuje."""
    registry = get_reporter_registry()
    consent_verifier = get_consent_verifier()
    if registry is None or consent_verifier is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie skonfigurowano ekstraktora lub weryfikatora zgody reportera.",
        )
    image = file.file.read(settings.max_upload_size_bytes + 1)
    file.file.close()
    if not image or len(image) > settings.max_upload_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Zdjęcie jest puste lub przekracza dozwolony rozmiar.",
        )
    if not consent_verifier.verify_reporter_consent(
        consent_record_id,
        reporter_id=reporter_id,
        requested_by=principal.subject,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Nie potwierdzono aktualnej zgody na rejestrację reportera.",
        )
    try:
        registry.register_reference_photo(
            reporter_id,
            image,
            consent_record_id=consent_record_id,
            consent_verified=True,
        )
    except AIResourceUnavailable as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Brakuje wymaganych zasobów rozpoznawania reportera.",
        ) from error
    except (ValueError, RuntimeError) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from error

    session.add(
        AuditLog(
            action="reporter.reference_registered",
            actor=principal.subject,
            target_type="Reporter",
            target_id=None,
            details={"consent_record_id": consent_record_id},
        )
    )
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        registry.remove_reporter(reporter_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać audytu rejestracji reportera.",
        ) from error
    return ReporterRegistrationResponse(reporter_id=reporter_id)


@router.get("/{media_id}/progress", response_model=ProcessingProgressResponse)
def get_processing_progress(
    media_id: UUID,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:write")),
) -> ProcessingProgressResponse:
    """Zwraca bieżący etap przetwarzania wysłanego medium."""
    source = session.get(MediaFile, media_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nie znaleziono pliku.",
        )
    _require_media_access(source, principal)
    progress = get_media_progress(str(media_id))
    if progress is not None:
        response = ProcessingProgressResponse(
            percent=int(progress["percent"]),
            stage=str(progress["stage"]),
            status=source.status,
        )
        if source.status == MediaStatus.COMPLETED:
            clear_media_progress(str(media_id))
        return response
    if source.status == MediaStatus.COMPLETED:
        return ProcessingProgressResponse(
            percent=100,
            stage="Zakończono",
            status=source.status,
        )
    if source.status == MediaStatus.FAILED:
        return ProcessingProgressResponse(
            percent=0,
            stage="Przetwarzanie nie powiodło się",
            status=source.status,
        )
    return ProcessingProgressResponse(
        percent=0,
        stage="Oczekiwanie na przetwarzanie",
        status=source.status,
    )


@router.post("/{media_id}/process", response_model=ProcessResponse)
def process_uploaded_media(
    media_id: UUID,
    session: DbSession,
    language: Literal["pl", "en"] = "pl",
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:write")),
) -> ProcessResponse:
    """Uruchamia skonfigurowany potok dla wcześniej wgranego pliku."""
    source = session.scalar(
        select(MediaFile)
        .where(MediaFile.id == media_id)
        .with_for_update()
    )
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nie znaleziono pliku.",
        )
    _require_media_access(source, principal)
    if source.status not in {MediaStatus.UPLOADED, MediaStatus.FAILED}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Plik nie jest dostępny do przetwarzania.",
        )

    processor = get_media_processor()
    if processor is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie skonfigurowano implementacji potoku AI.",
        )
    config, retention = _active_processing_config(session, language)
    source_path = _storage_path(source.storage_key)
    if not source_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Plik źródłowy nie jest już dostępny.",
        )

    source.status = MediaStatus.PROCESSING
    session.commit()
    set_media_progress(str(media_id), 5, "Wysyłanie i weryfikowanie pliku")
    try:
        outcome = processor.process_file(
            source_path,
            media_id=str(source.id),
            config=config,
            on_progress=lambda percent, stage: set_media_progress(
                str(media_id),
                percent,
                stage,
            ),
        )
        output = _save_outcome(
            session,
            outcome,
            owner_id=_owner_id(principal),
            source=source,
            retention_seconds=retention,
        )
        set_media_progress(str(media_id), 100, "Zakończono")
    except Exception as error:
        session.rollback()
        clear_media_progress(str(media_id))
        source = session.get(MediaFile, media_id)
        if source is not None:
            source.status = MediaStatus.FAILED
            session.add(
                AuditLog(
                    action="media.processing_failed",
                    actor=str(principal.subject),
                    target_type="MediaFile",
                    target_id=media_id,
                    details={"error_type": type(error).__name__},
                )
            )
            session.commit()
        if isinstance(error, HTTPException):
            raise
        if isinstance(error, AIResourceUnavailable):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(error),
            ) from error
        logger.exception("Przetwarzanie pliku nie powiodło się; media_id=%s", media_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Przetwarzanie pliku nie powiodło się.",
        ) from error

    return ProcessResponse(
        media=_media_response(output),
        removed_words=outcome.removed_words,
        bytes_processed=outcome.bytes_processed,
        processing_seconds=outcome.processing_seconds,
    )


@router.get("/{media_id}/result")
def download_result(
    media_id: UUID,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:write")),
) -> FileResponse:
    """Pobiera przetworzony plik; właściciel lub media:read:any."""
    media = session.get(MediaFile, media_id)
    if media is None or media.status != MediaStatus.COMPLETED:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Nie znaleziono gotowego wyniku.",
        )
    _require_media_access(media, principal)
    path = _storage_path(media.storage_key)
    if not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Wynik został usunięty lub wygasł.",
        )
    return FileResponse(
        path,
        media_type=media.content_type,
        filename=media.original_filename,
    )


@router.get("/{media_id}/reversible-manifest")
def get_reversible_manifest(
    media_id: UUID,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:decrypt")),
) -> list[dict[str, str]]:
    """Zwraca wyłącznie szyfrogramy do odwrócenia; plaintext wymaga osobnego żądania."""
    media = session.get(MediaFile, media_id)
    if media is None or media.status != MediaStatus.COMPLETED:
        raise HTTPException(status_code=404, detail="Nie znaleziono pliku.")
    _require_media_access(media, principal)
    metric = session.scalar(
        select(ProcessingMetric)
        .where(ProcessingMetric.media_file_id == media_id)
        .order_by(ProcessingMetric.created_at.desc())
    )
    if metric is None:
        return []
    return metric.reversible_manifest or []


@router.post("/{media_id}/restore")
def restore_region(
    media_id: UUID,
    request: RestoreRegionRequest,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:decrypt")),
) -> Response:
    """Odszyfrowuje tylko manifestowany fragment po JWT z zakresem decrypt."""
    media = session.get(MediaFile, media_id)
    if media is None or media.status != MediaStatus.COMPLETED:
        raise HTTPException(status_code=404, detail="Nie znaleziono pliku.")
    _require_media_access(media, principal)
    metrics = session.scalars(
        select(ProcessingMetric).where(ProcessingMetric.media_file_id == media_id)
    ).all()
    manifest = [
        item
        for metric in metrics
        for item in (metric.reversible_manifest or [])
    ]
    entry = next(
        (
            item
            for item in manifest
            if item.get("category") == request.category
            and item.get("ciphertext") == request.ciphertext
        ),
        None,
    )
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Szyfrogram nie należy do manifestu tego pliku.",
        )
    try:
        restored = decrypt_fragment(
            request.ciphertext,
            associated_data=entry["associated_data"].encode("utf-8"),
            principal=principal,
        )
    except (CiphertextError, PermissionError, KeyError) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Nie można odtworzyć wskazanego fragmentu.",
        ) from error

    session.add(
        AuditLog(
            action="media.region_restored",
            actor=principal.subject,
            target_type="MediaFile",
            target_id=media_id,
            details={"category": request.category},
        )
    )
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nie można zapisać audytu odwrócenia.",
        ) from error
    return Response(content=restored, media_type="application/octet-stream")
