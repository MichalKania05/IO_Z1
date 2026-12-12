"""Stan bieżących zadań oraz przetwarzanie plików i RTSP."""

import time
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from shutil import rmtree
from threading import Lock
from typing import Protocol

import cv2

from app.ai.audio import AudioOutput, process_audio
from app.ai.face_tracker import AIResourceUnavailable
from app.ai.pipeline import ProcessingConfig
from app.ai.vision import VisualRun
from app.config import settings
from app.media.live import RtspPublisher, capture_segments, join_segments
from app.media.loader import (
    MediaInfo,
    MediaValidationError,
    load_file,
    validate_rtsp_url,
)
from app.media.reporter_id import ReporterIdentityRegistry
from app.media.transcoder import MediaTranscodeError, run_ffmpeg
from app.media.video import masked_video
from app.models import PseudonymizationCategory

Category = PseudonymizationCategory
Progress = Callable[[int, str], None]
Preview = Callable[[bytes], None]


@dataclass(frozen=True)
class MediaProcessingOutcome:
    output_path: Path
    bytes_processed: int
    removed_words: int
    processing_seconds: float
    duration_seconds: float
    counts: dict[str, int] = field(default_factory=dict)
    original_path: Path | None = None


class ConsentVerifier(Protocol):
    def verify_reporter_consent(
        self, consent_record_id: str, *, reporter_id: str, requested_by: str
    ) -> bool: ...


_media_processor = None
_reporter_registry: ReporterIdentityRegistry | None = None
_consent_verifier: ConsentVerifier | None = None
_media_progress: dict[str, dict[str, int | str]] = {}
_live_previews: dict[tuple[str, str], bytes | None] = {}
_live_lock = Lock()


def set_media_progress(media_id: str, percent: int, stage: str) -> None:
    _media_progress[media_id] = {"percent": max(0, min(100, percent)), "stage": stage}


def get_media_progress(media_id: str) -> dict[str, int | str] | None:
    return _media_progress.get(media_id)


def clear_media_progress(media_id: str) -> None:
    _media_progress.pop(media_id, None)


def start_live_preview(owner: str, job_id: str) -> bool:
    with _live_lock:
        if any(
            active_owner == owner or active_job == job_id
            for active_owner, active_job in _live_previews
        ):
            return False
        _live_previews[owner, job_id] = None
        return True


def set_live_preview(owner: str, job_id: str, image: bytes) -> None:
    with _live_lock:
        if (owner, job_id) in _live_previews:
            _live_previews[owner, job_id] = image


def get_live_preview(owner: str, job_id: str) -> bytes | None:
    with _live_lock:
        return _live_previews.get((owner, job_id))


def clear_live_preview(owner: str, job_id: str) -> None:
    with _live_lock:
        _live_previews.pop((owner, job_id), None)


def configure_media_processor(processor: "FFmpegMediaProcessor") -> None:
    global _media_processor
    _media_processor = processor


def get_media_processor() -> "FFmpegMediaProcessor | None":
    return _media_processor


def configure_reporter_registry(registry: ReporterIdentityRegistry) -> None:
    global _reporter_registry
    _reporter_registry = registry


def get_reporter_registry() -> ReporterIdentityRegistry | None:
    return _reporter_registry


def configure_consent_verifier(verifier: ConsentVerifier | None) -> None:
    global _consent_verifier
    _consent_verifier = verifier


def get_consent_verifier() -> ConsentVerifier | None:
    return _consent_verifier


class FFmpegMediaProcessor:
    """Analiza mediów i zapis wyniku w prywatnym katalogu roboczym."""

    def __init__(self) -> None:
        cv2.setNumThreads(settings.inference_threads)

    @staticmethod
    def _check_categories(info: MediaInfo, config: ProcessingConfig) -> None:
        image = info.video_codec and config.enabled_categories & {
            Category.FACE,
            Category.TXT,
        }
        voice = info.audio_codec and Category.VOICE in config.enabled_categories
        if not image and not voice:
            raise MediaValidationError(
                "Wybierz kategorie pasujące do ścieżek materiału."
            )

    @staticmethod
    def _visual(config: ProcessingConfig) -> VisualRun:
        return VisualRun(
            config.enabled_categories,
            get_reporter_registry(),
            config.reporter_id,
            config.language,
        )

    def process_file(
        self,
        source_path: Path,
        *,
        media_id: str,
        config: ProcessingConfig,
        working_dir: Path,
        on_progress: Progress | None = None,
    ) -> MediaProcessingOutcome:
        started = time.monotonic()
        info = load_file(source_path)
        self._check_categories(info, config)
        visual = (
            self._visual(config)
            if info.video_codec
            and config.enabled_categories & {Category.FACE, Category.TXT}
            else None
        )
        output = working_dir / ("result.mp4" if info.video_codec else "result.mp3")
        audio = self._render(
            source_path,
            info,
            output,
            working_dir,
            config,
            visual,
            on_progress=on_progress,
        )
        counts = Counter(visual.counts if visual else {})
        self._count_audio(counts, audio)
        return MediaProcessingOutcome(
            output,
            source_path.stat().st_size,
            audio.removed_words if audio else 0,
            time.monotonic() - started,
            info.duration_seconds or 0,
            dict(counts),
        )

    @staticmethod
    def _count_audio(counts: Counter[str], audio: AudioOutput | None) -> None:
        if audio:
            counts["asr_words"] += audio.recognized_words
            counts["reporter_audio_ms"] += audio.reporter_milliseconds

    def _render(
        self,
        source: Path,
        info: MediaInfo,
        output: Path,
        work: Path,
        config: ProcessingConfig,
        visual: VisualRun | None,
        *,
        on_progress: Progress | None = None,
        on_preview: Preview | None = None,
        live: bool = False,
        time_offset: float = 0,
    ) -> AudioOutput | None:
        duration = info.duration_seconds or 0.01
        video = work / "masked.mp4" if visual else source
        use_voice = info.audio_codec and Category.VOICE in config.enabled_categories

        def render_speech() -> AudioOutput | None:
            if not use_voice:
                return None
            if on_progress:
                on_progress(85, "Rozpoznawanie mowy i modyfikacja głosu")
            registry = get_reporter_registry()
            refs = (
                registry.voice_references(config.reporter_id)
                if registry and config.reporter_id
                else ()
            )
            return process_audio(
                source,
                work,
                language=config.language,
                removed_terms=config.removed_voice_terms,
                voice_references=refs,
                duration=duration,
            )

        def render_image() -> None:
            if visual:
                masked_video(
                    source,
                    video,
                    visual,
                    duration,
                    on_progress,
                    on_preview,
                    live=live,
                    time_offset=time_offset,
                )

        if live and visual and use_voice:
            with ThreadPoolExecutor(max_workers=1) as worker:
                speech = worker.submit(render_speech)
                render_image()
                audio = speech.result()
        else:
            render_image()
            audio = render_speech()
        if on_progress:
            on_progress(93, "Zapisywanie wyniku")
        self._encode(video, source, output, info, audio, visual is not None)
        return audio

    @staticmethod
    def _encode(
        video: Path,
        source: Path,
        output: Path,
        info: MediaInfo,
        audio: AudioOutput | None,
        masked: bool,
    ) -> None:
        pcm = (
            ["-f", "s16le", "-ar", "48000", "-ac", "2", "-i", str(audio.path)]
            if audio
            else []
        )
        if info.video_codec:
            args = ["-i", str(video)]
            audio_source = 0
            if audio:
                args.extend(pcm)
                audio_source = 1
            elif masked and info.audio_codec:
                args.extend(["-i", str(source)])
                audio_source = 1
            args.extend(
                [
                    "-map",
                    "0:V:0",
                    "-map",
                    f"{audio_source}:a:0?",
                    "-c:a",
                    "aac",
                    "-movflags",
                    "+faststart",
                ]
            )
            if masked or info.video_codec == "h264":
                args.extend(["-c:v", "copy"])
            else:
                args.extend(
                    ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
                )
        else:
            if not audio:
                raise MediaValidationError("Dla MP3 wybierz modyfikację głosu.")
            args = [*pcm, "-map", "0:a:0", "-c:a", "libmp3lame", "-q:a", "3"]
        args.extend(["-map_metadata", "-1", "-map_chapters", "-1", str(output)])
        run_ffmpeg(
            args,
            timeout=max(30, (info.duration_seconds or 1) * 3),
            stage="zapis wyniku",
        )

    def process_rtsp(
        self,
        source_url: str,
        *,
        config: ProcessingConfig,
        max_duration_seconds: int,
        working_dir: Path,
        job_id: str,
        on_preview: Preview | None = None,
    ) -> MediaProcessingOutcome:
        started = time.monotonic()
        source = validate_rtsp_url(source_url)
        visual = self._visual(config)
        publisher = (
            RtspPublisher(settings.rtsp_output_url.get_secret_value(), job_id)
            if settings.rtsp_output_url
            else None
        )
        relay = ThreadPoolExecutor(max_workers=1) if publisher else None
        publications = deque()
        inputs, outputs = [], []
        counts: Counter[str] = Counter()
        removed, duration = 0, 0.0
        capture_started = time.monotonic()
        segments = capture_segments(source, working_dir, max_duration_seconds)
        try:
            for index, (clip_path, begin, end) in enumerate(segments):
                try:
                    info = load_file(clip_path)
                except MediaValidationError:
                    if end - begin < 0.1:
                        continue
                    raise
                if not inputs:
                    self._check_categories(info, config)
                path = working_dir / f"masked-{index:04d}.mp4"
                work = working_dir / f"work-{index:04d}"
                work.mkdir(mode=0o700)
                audio = self._render(
                    clip_path,
                    info,
                    path,
                    work,
                    config,
                    visual,
                    on_preview=on_preview,
                    live=True,
                    time_offset=begin,
                )
                age = time.monotonic() - capture_started - begin
                if age > 15:
                    raise MediaTranscodeError(
                        "Przetwarzanie RTSP przekroczyło budżet 15 sekund."
                    )
                if relay and publisher:
                    publications.append(
                        relay.submit(
                            publisher.send,
                            path,
                            capture_started=capture_started,
                            fragment_start=begin,
                        )
                    )
                    while publications and publications[0].done():
                        counts["rtsp_delay_ms"] = max(
                            counts["rtsp_delay_ms"], publications.popleft().result()
                        )
                else:
                    counts["rtsp_delay_ms"] = max(
                        counts["rtsp_delay_ms"], round(age * 1000)
                    )
                self._count_audio(counts, audio)
                removed += audio.removed_words if audio else 0
                inputs.append(clip_path)
                outputs.append(path)
                duration = end
                rmtree(work)
            for publication in publications:
                counts["rtsp_delay_ms"] = max(
                    counts["rtsp_delay_ms"], publication.result()
                )
        finally:
            segments.close()
            if relay:
                relay.shutdown(cancel_futures=True)
            if publisher:
                publisher.close()

        if not outputs:
            raise AIResourceUnavailable("Brak przetworzonych klatek RTSP.")
        counts.update(visual.counts)
        original, result = working_dir / "recorded.mp4", working_dir / "result.mp4"
        join_segments(inputs, original, duration)
        join_segments(outputs, result, duration)
        return MediaProcessingOutcome(
            result,
            original.stat().st_size,
            removed,
            time.monotonic() - started,
            duration,
            dict(counts),
            original,
        )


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
