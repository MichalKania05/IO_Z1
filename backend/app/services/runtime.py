"""Rejestry implementacji AI i przetwarzania mediów konfigurowane przez aplikację."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
import time
from collections.abc import Callable
import tempfile

from app.ai.face_tracker import AIResourceUnavailable
from app.ai.pipeline import ProcessingConfig
from app.media.loader import load_file, load_rtsp
from app.media.transcoder import FFmpegTranscoder
from app.media.reporter_id import ReporterIdentityRegistry
from app.models import PseudonymizationCategory


@dataclass(frozen=True)
class MediaProcessingOutcome:
    """Plik wyjściowy i metryki zwrócone przez implementację potoku."""

    output_path: Path
    bytes_processed: int
    removed_words: int
    processing_seconds: float
    reversible_manifest: list[dict[str, str]]


class MediaProcessor(Protocol):
    """Interfejs integracji konkretnego transkodera i adapterów AI."""

    def process_file(
        self,
        source_path: Path,
        *,
        media_id: str,
        config: ProcessingConfig,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> MediaProcessingOutcome:
        """Pseudonimizuje plik i zapisuje wynik w katalogu magazynu mediów."""

    def process_rtsp(
        self,
        source_url: str,
        *,
        config: ProcessingConfig,
        max_duration_seconds: int,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> MediaProcessingOutcome:
        """Przetwarza do 30 minut zweryfikowanego strumienia RTSP."""


class ConsentVerifier(Protocol):
    """Weryfikuje zapis zgody w zaufanym, niezależnym źródle."""

    def verify_reporter_consent(
        self,
        consent_record_id: str,
        *,
        reporter_id: str,
        requested_by: str,
    ) -> bool:
        """Potwierdza zakres i aktualność zgody na wzorzec twarzy reportera."""


_media_processor: MediaProcessor | None = None
_reporter_registry: ReporterIdentityRegistry | None = None
_consent_verifier: ConsentVerifier | None = None
_media_progress: dict[str, dict[str, int | str]] = {}


def set_media_progress(
    media_id: str,
    percent: int,
    stage: str,
) -> None:
    """Aktualizuje chwilowy postęp przetwarzania medium."""
    _media_progress[media_id] = {
        "percent": max(0, min(100, percent)),
        "stage": stage,
    }


def get_media_progress(media_id: str) -> dict[str, int | str] | None:
    """Zwraca pamięciowy postęp procesu dla jednego pliku."""
    return _media_progress.get(media_id)


def clear_media_progress(media_id: str) -> None:
    """Usuwa wpis postępu po zakończeniu lub błędzie procesu."""
    _media_progress.pop(media_id, None)


def configure_media_processor(processor: MediaProcessor) -> None:
    """Rejestruje implementację potoku dostarczoną przez wdrożenie."""
    global _media_processor
    _media_processor = processor


def get_media_processor() -> MediaProcessor | None:
    """Zwraca aktualnie skonfigurowany procesor lub None."""
    return _media_processor


def configure_reporter_registry(registry: ReporterIdentityRegistry) -> None:
    """Rejestruje magazyn wzorców reportera dla bieżącego procesu."""
    global _reporter_registry
    _reporter_registry = registry


def get_reporter_registry() -> ReporterIdentityRegistry | None:
    """Zwraca rejestr reportera skonfigurowany przez wdrożenie."""
    return _reporter_registry


def configure_consent_verifier(verifier: ConsentVerifier) -> None:
    """Rejestruje weryfikator zgód używany przy danych biometrycznych."""
    global _consent_verifier
    _consent_verifier = verifier


def get_consent_verifier() -> ConsentVerifier | None:
    """Zwraca zaufany weryfikator zgód lub None."""
    return _consent_verifier


class FFmpegMediaProcessor:
    """Przetwarza wideo lokalnym detektorem twarzy i transkoduje przez FFmpeg."""

    def __init__(self) -> None:
        self._transcoder = FFmpegTranscoder()

    def process_file(
        self,
        source_path: Path,
        *,
        media_id: str,
        config: ProcessingConfig,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> MediaProcessingOutcome:
        started = time.perf_counter()
        if not media_id.strip():
            raise ValueError("Media ID nie może być pusty.")
        if config.enabled_categories != frozenset({PseudonymizationCategory.FACE}):
            raise AIResourceUnavailable(
                "Obecnie obsługiwana jest wyłącznie kategoria twarzy. "
                "Wyłącz reguły tekstu i głosu."
            )

        from app.config import settings

        media = load_file(source_path)
        if media.video_codec is None:
            raise AIResourceUnavailable(
                "Maskowanie twarzy wymaga pliku wideo z obrazem."
            )
        root = settings.media_storage_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        output = root / f"processed-{media_id}.mp4"
        output.unlink(missing_ok=True)
        try:
            manifest = self._pseudonymize_video(
                source_path,
                output,
                media_id=media_id,
                duration_seconds=media.duration_seconds,
                on_progress=on_progress,
            )
        except Exception:
            output.unlink(missing_ok=True)
            raise

        return MediaProcessingOutcome(
            output_path=output,
            bytes_processed=source_path.stat().st_size,
            removed_words=0,
            processing_seconds=time.perf_counter() - started,
            reversible_manifest=manifest,
        )

    def _pseudonymize_video(
        self,
        source_path: Path,
        output_path: Path,
        *,
        media_id: str,
        duration_seconds: float | None,
        on_progress: Callable[[int, str], None] | None,
    ) -> list[dict[str, str]]:
        try:
            import cv2
            import numpy as np
        except ImportError as error:
            raise AIResourceUnavailable(
                "Wykrywanie twarzy wymaga pakietu opencv-python-headless."
            ) from error

        from app.ai.opencv_face import create_face_tracker
        from app.config import settings

        root = settings.media_storage_root.resolve()
        manifest: list[dict[str, str]] = []
        with tempfile.TemporaryDirectory(
            prefix=f".work-{media_id}-",
            dir=root,
        ) as working_directory:
            silent_video = Path(working_directory) / "masked.mp4"
            capture = cv2.VideoCapture(str(source_path))
            if not capture.isOpened():
                capture.release()
                raise AIResourceUnavailable(
                    "OpenCV nie może odczytać pliku wideo."
                )

            frame_rate = capture.get(cv2.CAP_PROP_FPS)
            total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
            if not np.isfinite(frame_rate) or frame_rate <= 0 or total_frames <= 0:
                capture.release()
                raise AIResourceUnavailable(
                    "Nie można ustalić liczby klatek ani liczby klatek na sekundę."
                )

            width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
            writer = cv2.VideoWriter(
                str(silent_video),
                cv2.VideoWriter_fourcc(*"mp4v"),
                frame_rate,
                (width, height),
            )
            if not writer.isOpened():
                capture.release()
                writer.release()
                raise AIResourceUnavailable(
                    "OpenCV nie może utworzyć tymczasowego pliku wideo."
                )

            tracker = create_face_tracker()
            frame_index = 0
            try:
                while True:
                    success, frame = capture.read()
                    if not success:
                        break
                    encoded_success, encoded_frame = cv2.imencode(".jpg", frame)
                    if not encoded_success:
                        raise AIResourceUnavailable(
                            "Nie można zakodować klatki do wykrywania twarzy."
                        )

                    result = tracker.process_frame(
                        encoded_frame.tobytes(),
                        frame_index,
                        media_id=media_id,
                    )
                    decoded_frame = cv2.imdecode(
                        np.frombuffer(
                            result.pseudonymized_jpeg,
                            dtype=np.uint8,
                        ),
                        cv2.IMREAD_COLOR,
                    )
                    if decoded_frame is None:
                        raise AIResourceUnavailable(
                            "Nie można odczytać zamaskowanej klatki."
                        )
                    writer.write(decoded_frame)
                    for region in result.reversible_regions:
                        manifest.append(
                            {
                                "category": "FACE",
                                "ciphertext": region.ciphertext,
                                "associated_data": (
                                    f"face:{media_id}:{region.frame_index}:"
                                    f"{region.track_id}"
                                ),
                            }
                        )
                    if len(manifest) > 10_000:
                        raise AIResourceUnavailable(
                            "Wynik zawiera zbyt wiele odwracalnych regionów twarzy."
                        )

                    frame_index += 1
                    if on_progress and frame_index % 5 == 0:
                        percent = 15 + int(
                            min(1.0, frame_index / total_frames) * 70
                        )
                        on_progress(percent, "Wykrywanie i maskowanie twarzy")
            finally:
                capture.release()
                writer.release()

            if frame_index == 0:
                raise AIResourceUnavailable("Nie udało się odczytać klatek wideo.")

            duration = duration_seconds or frame_index / frame_rate
            return self._finish_video(
                silent_video,
                source_path,
                output_path,
                duration_seconds=duration,
                manifest=manifest,
                on_progress=on_progress,
            )

    def _finish_video(
        self,
        silent_video: Path,
        source_path: Path,
        output_path: Path,
        *,
        duration_seconds: float,
        manifest: list[dict[str, str]],
        on_progress: Callable[[int, str], None] | None,
    ) -> list[dict[str, str]]:
        self._transcoder.mux_original_audio(
            silent_video,
            source_path,
            output_path,
            duration_seconds=duration_seconds,
            on_progress=on_progress,
        )
        if on_progress:
            on_progress(100, "Zakończono")
        return manifest

    def process_rtsp(
        self,
        source_url: str,
        *,
        config: ProcessingConfig,
        max_duration_seconds: int,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> MediaProcessingOutcome:
        started = time.perf_counter()
        if config.enabled_categories != frozenset({PseudonymizationCategory.FACE}):
            raise AIResourceUnavailable(
                "Obecnie obsługiwana jest wyłącznie kategoria twarzy. "
                "Wyłącz reguły tekstu i głosu."
            )

        from app.config import settings

        media = load_rtsp(source_url)
        root = settings.media_storage_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        temporary = root / f".rtsp-source-{time.time_ns()}.mp4"
        try:
            self._transcoder.transcode(
                media,
                temporary,
                duration_seconds=min(max_duration_seconds, 1800),
                on_progress=on_progress,
            )
            outcome = self.process_file(
                temporary,
                media_id=f"rtsp-{time.time_ns()}",
                config=config,
                on_progress=on_progress,
            )
            return MediaProcessingOutcome(
                output_path=outcome.output_path,
                bytes_processed=temporary.stat().st_size,
                removed_words=0,
                processing_seconds=time.perf_counter() - started,
                reversible_manifest=outcome.reversible_manifest,
            )
        finally:
            temporary.unlink(missing_ok=True)


ALL_ADMIN_SCOPES = frozenset(
    {
        "users:write",
        "config:write",
        "media:write",
        "media:read:any",
        "media:decrypt",
        "reporter:write",
        "stats:read:any",
        "stats:read:own",
        "audit:read",
    }
)

DEFAULT_USER_SCOPES = frozenset(
    {
        "media:write",
        "media:decrypt",
        "reporter:write",
        "stats:read:own",
    }
)

ALLOWED_SCOPES = ALL_ADMIN_SCOPES | DEFAULT_USER_SCOPES
ALLOWED_CATEGORIES = frozenset(PseudonymizationCategory)
