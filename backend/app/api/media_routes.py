"""Media, szyfrowany magazyn, podgląd RTSP i wzorce reportera."""

import logging
import math
import mimetypes
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

import cv2
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.ai.audio import read_mono, speaker_embedding
from app.ai.face_tracker import AIResourceUnavailable
from app.ai.pipeline import ProcessingConfig
from app.auth.dependencies import require_scopes
from app.auth.security import AuthenticatedPrincipal
from app.config import MAX_RETENTION_SECONDS, MIN_RETENTION_SECONDS, settings
from app.crypto_retention.cipher import CiphertextError, decrypt_fragment
from app.crypto_retention.media_cipher import (
    clear_blocks,
    materialize_media,
    read_header,
    seal_media,
    working_directory,
)
from app.crypto_retention.retention_job import _resolve_storage_path, expires_at
from app.database import get_db
from app.media.loader import (
    MediaLoadError,
    MediaToolUnavailable,
    MediaValidationError,
    load_file,
    validate_rtsp_url,
)
from app.media.transcoder import MediaTranscodeError
from app.models import (
    AuditLog,
    ConfigRule,
    MediaFile,
    MediaStatus,
    ProcessingDetail,
    ProcessingMetric,
)
from app.models import PseudonymizationCategory as Category
from app.services.runtime import (
    MediaProcessingOutcome,
    clear_live_preview,
    clear_media_progress,
    get_consent_verifier,
    get_live_preview,
    get_media_processor,
    get_media_progress,
    get_reporter_registry,
    set_live_preview,
    set_media_progress,
    start_live_preview,
)

router = APIRouter(prefix="/media", tags=["media"])
logger = logging.getLogger(__name__)
DbSession = Annotated[Session, Depends(get_db)]
MediaOperator = Annotated[
    AuthenticatedPrincipal, Depends(require_scopes("media:write"))
]
Restorer = Annotated[AuthenticatedPrincipal, Depends(require_scopes("media:decrypt"))]
ReporterOperator = Annotated[
    AuthenticatedPrincipal, Depends(require_scopes("reporter:write"))
]
Language = Literal["pl", "en"]
REPORTER_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
NO_STORE = {"Cache-Control": "private, no-store"}


class MediaResponse(BaseModel):
    id: UUID
    original_filename: str
    content_type: str
    file_size_bytes: int
    duration_seconds: int | None
    status: MediaStatus
    created_at: datetime
    expires_at: datetime | None = None


class ProcessingOptions(BaseModel):
    language: Language = "pl"
    categories: list[Category] | None = Field(default=None, max_length=3)
    retention_seconds: int | None = Field(
        default=None, ge=MIN_RETENTION_SECONDS, le=MAX_RETENTION_SECONDS
    )
    reporter_id: str | None = Field(default=None, pattern=REPORTER_PATTERN)
    removed_voice_terms: list[Annotated[str, Field(min_length=1, max_length=120)]] = (
        Field(default_factory=list, max_length=30)
    )


class RTSPProcessRequest(ProcessingOptions):
    url: str = Field(min_length=1, max_length=2048)
    duration_seconds: int = Field(default=20, ge=1, le=1800)
    job_id: UUID = Field(default_factory=uuid4)


class RestoreRegionRequest(BaseModel):
    category: Literal["FACE", "TXT", "VOICE"]
    ciphertext: str = Field(min_length=1, max_length=2_000_000)


class ProcessResponse(BaseModel):
    media: MediaResponse
    removed_words: int
    bytes_processed: int
    processing_seconds: float


class ProcessingProgressResponse(BaseModel):
    percent: int
    stage: str
    status: MediaStatus


class ReporterRegistrationResponse(BaseModel):
    reporter_id: str
    persistence: Literal["process-memory"] = "process-memory"


def _owner_id(principal: AuthenticatedPrincipal) -> UUID:
    try:
        return UUID(principal.subject)
    except ValueError as error:
        raise HTTPException(
            status_code=401, detail="Nieprawidłowa tożsamość."
        ) from error


def _require_media_access(media: MediaFile, principal: AuthenticatedPrincipal) -> None:
    if media.owner_id != _owner_id(principal) and not principal.has_scope(
        "media:read:any"
    ):
        raise HTTPException(status_code=404, detail="Nie znaleziono pliku.")


def _storage_path(storage_key: str) -> Path:
    return _resolve_storage_path(settings.media_storage_root, storage_key)


def _response(media: MediaFile) -> MediaResponse:
    return MediaResponse(
        id=media.id,
        original_filename=media.original_filename,
        content_type=media.content_type,
        file_size_bytes=media.file_size_bytes,
        duration_seconds=media.duration_seconds,
        status=media.status,
        created_at=media.created_at.replace(tzinfo=UTC)
        if media.created_at.tzinfo is None
        else media.created_at,
        expires_at=expires_at(media) if media.status == MediaStatus.COMPLETED else None,
    )


def _active_config(
    session: Session,
    options: ProcessingOptions,
    principal: AuthenticatedPrincipal,
) -> tuple[ProcessingConfig, int]:
    rules = session.scalars(
        select(ConfigRule).where(ConfigRule.enabled.is_(True))
    ).all()
    categories = (
        frozenset(rule.category for rule in rules)
        if options.categories is None
        else frozenset(options.categories)
    )
    if not categories:
        raise HTTPException(
            status_code=422, detail="Wybierz co najmniej jedną kategorię."
        )
    ttl = options.retention_seconds or min(
        (rule.retention_seconds for rule in rules),
        default=settings.default_retention_seconds,
    )
    reporter_key = None
    if options.reporter_id:
        reporter_key = f"{_owner_id(principal)}/{options.reporter_id}"
        registry, verifier = get_reporter_registry(), get_consent_verifier()
        records = registry.reference_records(reporter_key) if registry else ()
        if (
            not records
            or verifier is None
            or not all(
                verifier.verify_reporter_consent(
                    record,
                    reporter_id=options.reporter_id,
                    requested_by=principal.subject,
                )
                for record in records
            )
        ):
            raise HTTPException(
                status_code=422,
                detail="Najpierw zarejestruj zatwierdzony wzorzec reportera.",
            )
    return ProcessingConfig(
        categories, options.language, tuple(options.removed_voice_terms), reporter_key
    ), ttl


def _audit(session: Session, action: str, actor: str, target: UUID, **details) -> None:
    session.add(
        AuditLog(
            action=action,
            actor=actor,
            target_type="MediaFile",
            target_id=target,
            details=details,
        )
    )


def _save(
    session: Session,
    outcome: MediaProcessingOutcome,
    *,
    owner: UUID,
    source: MediaFile | None,
    original: Path,
    retention: int,
) -> ProcessResponse:
    result, result_id = outcome.output_path, uuid4()
    output_size, original_size = result.stat().st_size, original.stat().st_size
    if not (
        0 < output_size <= settings.max_upload_size_bytes
        and 0 < original_size <= settings.max_upload_size_bytes
        and math.isfinite(outcome.processing_seconds)
        and outcome.processing_seconds >= 0
    ):
        raise MediaTranscodeError("Wynik lub oryginał przekracza dopuszczalny rozmiar.")

    suffix = result.suffix
    original_name = source.original_filename if source else "nagranie-rtsp.mp4"
    output_key, original_key = (
        f"results/{result_id.hex}{suffix}",
        f"originals/{result_id.hex}{original.suffix}",
    )
    sealed_result, sealed_original = (
        _storage_path(output_key),
        _storage_path(original_key),
    )
    try:
        seal_media(result, sealed_result, output_key)
        seal_media(original, sealed_original, original_key)
        saved = MediaFile(
            id=result_id,
            owner_id=owner,
            original_filename=f"{Path(original_name).stem[:230]}-zamaskowany{suffix}",
            storage_key=output_key,
            content_type="video/mp4" if suffix == ".mp4" else "audio/mpeg",
            file_size_bytes=output_size,
            duration_seconds=math.ceil(outcome.duration_seconds),
            retention_seconds=retention,
            width_px=source.width_px if source else None,
            height_px=source.height_px if source else None,
            status=MediaStatus.COMPLETED,
        )
        session.add_all(
            [
                saved,
                ProcessingMetric(
                    media_file_id=result_id,
                    owner_id=owner,
                    bytes_processed=outcome.bytes_processed,
                    removed_words=outcome.removed_words,
                    processing_seconds=outcome.processing_seconds,
                ),
                ProcessingDetail(
                    media_file_id=result_id,
                    original_storage_key=original_key,
                    original_filename=original_name,
                    original_size_bytes=original_size,
                    output_bytes=output_size,
                    duration_seconds=outcome.duration_seconds,
                    counts=outcome.counts,
                ),
            ]
        )
        if source:
            source.status = MediaStatus.COMPLETED
            source.retention_seconds = retention
        _audit(session, "media.processing_completed", str(owner), result_id)
        session.commit()
    except Exception:
        session.rollback()
        sealed_result.unlink(missing_ok=True)
        sealed_original.unlink(missing_ok=True)
        raise
    if source:
        try:
            _storage_path(source.storage_key).unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "Kopia wejściowa %s pozostaje do usunięcia przez harmonogram.",
                source.id,
            )
    return ProcessResponse(
        media=_response(saved),
        bytes_processed=outcome.bytes_processed,
        removed_words=outcome.removed_words,
        processing_seconds=outcome.processing_seconds,
    )


def _write_upload(upload: UploadFile, path: Path, limit: int) -> int:
    size = 0
    try:
        with path.open("xb") as result:
            while data := upload.file.read(1024 * 1024):
                size += len(data)
                if size > limit:
                    raise HTTPException(
                        status_code=413,
                        detail="Przesłany plik przekracza limit rozmiaru.",
                    )
                result.write(data)
        if size == 0:
            raise HTTPException(status_code=422, detail="Przesłany plik jest pusty.")
    finally:
        upload.file.close()
    return size


def _error(error: Exception) -> HTTPException:
    if isinstance(error, HTTPException):
        return error
    if isinstance(error, SQLAlchemyError):
        return HTTPException(status_code=503, detail="Nie można zapisać metadanych.")
    if isinstance(error, (AIResourceUnavailable, MediaToolUnavailable)):
        return HTTPException(status_code=503, detail=str(error))
    if isinstance(error, (MediaLoadError, MediaTranscodeError, CiphertextError)):
        return HTTPException(status_code=422, detail=str(error))
    logger.error("Błąd przetwarzania (%s).", type(error).__name__)
    return HTTPException(
        status_code=500, detail="Przetwarzanie materiału nie powiodło się."
    )


@router.post("/upload", response_model=MediaResponse, status_code=201)
def upload_media(
    session: DbSession, principal: MediaOperator, file: UploadFile = File(...)
) -> MediaResponse:
    filename = Path((file.filename or "").replace("\\", "/")).name
    suffix = Path(filename).suffix.casefold()
    if suffix not in {
        f".{extension}" for extension in settings.supported_file_extensions
    }:
        raise HTTPException(status_code=415, detail="Obsługiwane są MP4, MOV i MP3.")
    owner_id, media_id = _owner_id(principal), uuid4()
    key = f"uploads/{media_id.hex}{suffix}"
    target = _storage_path(key)
    try:
        with working_directory() as directory:
            original = directory / f"input{suffix}"
            size = _write_upload(file, original, settings.max_upload_size_bytes)
            info = load_file(original)
            seal_media(original, target, key)
        media = MediaFile(
            id=media_id,
            owner_id=owner_id,
            original_filename=filename[:255],
            storage_key=key,
            content_type=mimetypes.guess_type(filename)[0]
            or "application/octet-stream",
            file_size_bytes=size,
            duration_seconds=math.ceil(info.duration_seconds or 0),
            width_px=info.width,
            height_px=info.height,
            status=MediaStatus.UPLOADED,
        )
        session.add(media)
        _audit(session, "media.uploaded", str(owner_id), media_id, file_size_bytes=size)
        session.commit()
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    except Exception as error:
        session.rollback()
        target.unlink(missing_ok=True)
        raise _error(error) from error
    return _response(media)


@router.post("/rtsp-process", response_model=ProcessResponse)
def process_rtsp(
    request: RTSPProcessRequest, session: DbSession, principal: MediaOperator
) -> ProcessResponse:
    processor = get_media_processor()
    if processor is None:
        raise HTTPException(status_code=503, detail="Potok jest niedostępny.")
    config, retention = _active_config(session, request, principal)
    owner_id, job_id = _owner_id(principal), str(request.job_id)
    session.rollback()
    try:
        source = validate_rtsp_url(request.url)
        if request.duration_seconds > settings.max_media_duration_seconds:
            raise MediaValidationError("Długość transmisji przekracza limit.")
    except MediaLoadError as error:
        raise _error(error) from error
    if not start_live_preview(str(owner_id), job_id):
        raise HTTPException(
            status_code=409, detail="Aktywna transmisja RTSP już istnieje."
        )
    try:
        with working_directory() as work:
            outcome = processor.process_rtsp(
                source.url,
                config=config,
                max_duration_seconds=request.duration_seconds,
                working_dir=work,
                job_id=job_id,
                on_preview=lambda frame: set_live_preview(str(owner_id), job_id, frame),
            )
            if outcome.original_path is None:
                raise MediaTranscodeError("Brakuje zapisu wejściowego RTSP.")
            return _save(
                session,
                outcome,
                owner=owner_id,
                source=None,
                original=outcome.original_path,
                retention=retention,
            )
    except HTTPException:
        raise
    except Exception as error:
        raise _error(error) from error
    finally:
        clear_live_preview(str(owner_id), job_id)


@router.get("/rtsp-preview/{job_id}")
def rtsp_preview(job_id: UUID, principal: MediaOperator) -> Response:
    jpeg = get_live_preview(str(_owner_id(principal)), str(job_id))
    return (
        Response(jpeg, media_type="image/jpeg", headers=NO_STORE)
        if jpeg
        else Response(status_code=204, headers=NO_STORE)
    )


@router.get("/results", response_model=list[MediaResponse])
def list_results(session: DbSession, principal: MediaOperator) -> list[MediaResponse]:
    statement = (
        select(MediaFile)
        .join(ProcessingMetric, ProcessingMetric.media_file_id == MediaFile.id)
        .where(
            MediaFile.owner_id == _owner_id(principal),
            MediaFile.status == MediaStatus.COMPLETED,
        )
        .order_by(MediaFile.created_at.desc())
        .limit(100)
    )
    now = datetime.now(UTC)
    return [
        _response(item)
        for item in session.scalars(statement).unique()
        if expires_at(item) > now
    ]


def _reporter(reporter_id: str, consent: str, principal: AuthenticatedPrincipal):
    if not re.fullmatch(REPORTER_PATTERN, reporter_id):
        raise HTTPException(
            status_code=422, detail="Użyj liter A–Z, cyfr, podkreślenia i łącznika."
        )
    registry, verifier = get_reporter_registry(), get_consent_verifier()
    if registry is None or verifier is None:
        raise HTTPException(
            status_code=503, detail="Skonfiguruj rejestr zgód reportera."
        )
    if not verifier.verify_reporter_consent(
        consent, reporter_id=reporter_id, requested_by=principal.subject
    ):
        raise HTTPException(
            status_code=403,
            detail="Brak zweryfikowanej zgody dla tego reportera i operatora.",
        )
    return registry, f"{_owner_id(principal)}/{reporter_id}"


def _audit_reference(
    session: Session, principal: AuthenticatedPrincipal, action: str
) -> None:
    session.add(
        AuditLog(action=action, actor=principal.subject, target_type="Reporter")
    )
    try:
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise _error(error) from error


@router.post(
    "/reporters/{reporter_id}/reference",
    response_model=ReporterRegistrationResponse,
    status_code=201,
)
def register_reporter_reference(
    reporter_id: str,
    session: DbSession,
    principal: ReporterOperator,
    file: UploadFile = File(...),
    consent_record_id: str = Form(min_length=1, max_length=255),
) -> ReporterRegistrationResponse:
    registry, key = _reporter(reporter_id, consent_record_id, principal)
    image = file.file.read(8_000_001)
    file.file.close()
    if not image or len(image) > 8_000_000:
        raise HTTPException(status_code=413, detail="Użyj zdjęcia o rozmiarze do 8 MB.")
    try:
        registry.register_reference_photo(
            key, image, consent_record_id=consent_record_id, consent_verified=True
        )
    except AIResourceUnavailable as error:
        raise _error(error) from error
    except (cv2.error, ValueError) as error:
        raise HTTPException(
            status_code=422, detail="Dodaj wyraźne zdjęcie jednej osoby."
        ) from error
    _audit_reference(session, principal, "reporter.reference_registered")
    return ReporterRegistrationResponse(reporter_id=reporter_id)


@router.post(
    "/reporters/{reporter_id}/voice-reference",
    response_model=ReporterRegistrationResponse,
    status_code=201,
)
def register_voice_reference(
    reporter_id: str,
    session: DbSession,
    principal: ReporterOperator,
    file: UploadFile = File(...),
    consent_record_id: str = Form(min_length=1, max_length=255),
) -> ReporterRegistrationResponse:
    registry, key = _reporter(reporter_id, consent_record_id, principal)
    if consent_record_id not in registry.reference_records(key):
        raise HTTPException(
            status_code=422, detail="Najpierw dodaj zdjęcie z tą samą zgodą."
        )
    try:
        with working_directory() as work:
            sample = work / "sample"
            _write_upload(file, sample, 12_000_000)
            pcm = read_mono(sample, work, limit_seconds=20)
            vector = speaker_embedding(pcm)
            del pcm
        if vector is None:
            raise ValueError("Próbka zawiera zbyt mało mowy.")
        registry.register_voice_embedding(key, vector)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (MediaLoadError, MediaTranscodeError, AIResourceUnavailable) as error:
        raise _error(error) from error
    _audit_reference(session, principal, "reporter.voice_registered")
    return ReporterRegistrationResponse(reporter_id=reporter_id)


@router.delete("/reporters/{reporter_id}", status_code=204)
def remove_reporter(
    reporter_id: str, session: DbSession, principal: ReporterOperator
) -> Response:
    registry = get_reporter_registry()
    if registry:
        registry.remove_reporter(f"{_owner_id(principal)}/{reporter_id}")
    _audit_reference(session, principal, "reporter.references_removed")
    return Response(status_code=204)


@router.get("/{media_id}/progress", response_model=ProcessingProgressResponse)
def get_processing_progress(
    media_id: UUID, session: DbSession, principal: MediaOperator
) -> ProcessingProgressResponse:
    source = session.get(MediaFile, media_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Nie znaleziono pliku.")
    _require_media_access(source, principal)
    progress = get_media_progress(str(media_id))
    if progress is not None:
        return ProcessingProgressResponse(**progress, status=source.status)
    if source.status == MediaStatus.COMPLETED:
        return ProcessingProgressResponse(
            percent=100, stage="Zakończono", status=source.status
        )
    stage = (
        "Przetwarzanie nie powiodło się"
        if source.status == MediaStatus.FAILED
        else "Oczekiwanie"
    )
    return ProcessingProgressResponse(percent=0, stage=stage, status=source.status)


@router.post("/{media_id}/process", response_model=ProcessResponse)
def process_uploaded_media(
    media_id: UUID,
    session: DbSession,
    principal: MediaOperator,
    options: ProcessingOptions | None = None,
    language: Language = Query(default="pl"),
) -> ProcessResponse:
    source = session.get(MediaFile, media_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Nie znaleziono pliku.")
    _require_media_access(source, principal)
    processor = get_media_processor()
    if processor is None:
        raise HTTPException(status_code=503, detail="Potok jest niedostępny.")
    config, retention = _active_config(
        session, options or ProcessingOptions(language=language), principal
    )
    key = source.storage_key
    stored_input = _storage_path(key)
    if expires_at(source) <= datetime.now(UTC) or not stored_input.is_file():
        raise HTTPException(
            status_code=410, detail="Materiał wejściowy wygasł lub został przetworzony."
        )
    claim = session.execute(
        update(MediaFile)
        .where(
            MediaFile.id == media_id,
            MediaFile.status.in_([MediaStatus.UPLOADED, MediaStatus.FAILED]),
        )
        .values(status=MediaStatus.PROCESSING)
    )
    if not claim.rowcount:
        raise HTTPException(
            status_code=409, detail="Plik jest już przetwarzany lub zakończony."
        )
    session.commit()
    set_media_progress(str(media_id), 5, "Odczyt materiału")
    try:
        with working_directory() as work:
            original = work / f"input{stored_input.suffix}"
            materialize_media(stored_input, key, original)
            outcome = processor.process_file(
                original,
                media_id=str(media_id),
                config=config,
                working_dir=work,
                on_progress=lambda percent, stage: set_media_progress(
                    str(media_id), percent, stage
                ),
            )
            return _save(
                session,
                outcome,
                owner=_owner_id(principal),
                source=source,
                original=original,
                retention=retention,
            )
    except Exception as error:
        session.rollback()
        source = session.get(MediaFile, media_id)
        if source and source.status == MediaStatus.PROCESSING:
            source.status = MediaStatus.FAILED
            _audit(
                session,
                "media.processing_failed",
                principal.subject,
                media_id,
                error_type=type(error).__name__,
            )
            session.commit()
        if isinstance(error, HTTPException):
            raise
        raise _error(error) from error
    finally:
        clear_media_progress(str(media_id))


def _completed_result(
    session: Session, media_id: UUID, principal: AuthenticatedPrincipal
) -> MediaFile:
    media = session.get(MediaFile, media_id)
    if not media or media.status != MediaStatus.COMPLETED:
        raise HTTPException(status_code=404, detail="Nie znaleziono gotowego wyniku.")
    _require_media_access(media, principal)
    if expires_at(media) <= datetime.now(UTC):
        raise HTTPException(status_code=410, detail="Wynik wygasł.")
    if not session.scalar(
        select(ProcessingMetric.id)
        .where(ProcessingMetric.media_file_id == media_id)
        .limit(1)
    ):
        raise HTTPException(status_code=404, detail="Nie znaleziono gotowego wyniku.")
    return media


def _download(key: str, filename: str, mime: str) -> StreamingResponse:
    try:
        source = _storage_path(key).open("rb")
    except FileNotFoundError as error:
        raise HTTPException(status_code=410, detail="Plik wygasł.") from error
    try:
        header, size = read_header(source, key)
    except (CiphertextError, OSError) as error:
        source.close()
        raise HTTPException(
            status_code=422, detail="Nie można odszyfrować pliku."
        ) from error
    return StreamingResponse(
        clear_blocks(source, key, header, size),
        media_type=mime,
        headers={
            **NO_STORE,
            "Content-Length": str(size),
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
        },
        background=BackgroundTask(source.close),
    )


@router.get("/{media_id}/result")
def download_result(
    media_id: UUID, session: DbSession, principal: MediaOperator
) -> StreamingResponse:
    media = _completed_result(session, media_id, principal)
    return _download(media.storage_key, media.original_filename, media.content_type)


@router.get("/{media_id}/original")
def download_original(
    media_id: UUID, session: DbSession, principal: Restorer
) -> StreamingResponse:
    _completed_result(session, media_id, principal)
    detail = session.get(ProcessingDetail, media_id)
    if detail is None:
        raise HTTPException(
            status_code=404, detail="Ten przebieg nie ma kopii oryginału."
        )
    _audit(session, "media.original_restored", principal.subject, media_id)
    session.commit()
    return _download(
        detail.original_storage_key,
        detail.original_filename,
        "application/octet-stream",
    )


@router.get("/{media_id}/reversible-manifest")
def get_reversible_manifest(
    media_id: UUID,
    session: DbSession,
    principal: AuthenticatedPrincipal = Depends(require_scopes("media:decrypt")),
) -> list[dict[str, str]]:
    """Zwraca wyłącznie szyfrogramy do odwrócenia; plaintext wymaga osobnego żądania."""
    _completed_result(session, media_id, principal)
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
    _completed_result(session, media_id, principal)
    metrics = session.scalars(
        select(ProcessingMetric).where(ProcessingMetric.media_file_id == media_id)
    ).all()
    manifest = [
        item for metric in metrics for item in (metric.reversible_manifest or [])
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
