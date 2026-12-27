"""Transkodowanie oraz ekstrakcja klatek i ścieżek audio przez FFmpeg."""

import math
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from app.config import settings
from app.media.loader import (
    MediaInfo,
    MediaToolUnavailable,
    RTSPSource,
    validate_rtsp_url,
)


class MediaTranscodeError(Exception):
    """Nie udało się wykonać operacji FFmpeg."""


class MediaTranscodeValidationError(MediaTranscodeError):
    """Parametry transkodowania są nieprawidłowe lub nieobsługiwane."""


class FFmpegTranscoder:
    """Uruchamia FFmpeg z argumentami bez powłoki i limitami czasu."""

    def _duration(
        self,
        media: MediaInfo,
        requested_seconds: float | None,
    ) -> float:
        if requested_seconds is None:
            if isinstance(media.source, RTSPSource):
                raise MediaTranscodeValidationError(
                    "Dla strumienia RTSP należy jawnie podać czas przetwarzania."
                )
            requested_seconds = media.duration_seconds

        if (
            requested_seconds is None
            or not math.isfinite(requested_seconds)
            or requested_seconds <= 0
            or requested_seconds > settings.max_media_duration_seconds
        ):
            raise MediaTranscodeValidationError(
                "Czas transkodowania musi mieścić się w zakresie do 30 minut."
            )
        if (
            not isinstance(media.source, RTSPSource)
            and media.duration_seconds is not None
            and requested_seconds > media.duration_seconds + 0.01
        ):
            raise MediaTranscodeValidationError(
                "Czas transkodowania przekracza długość pliku źródłowego."
            )
        return requested_seconds

    def _input_arguments(self, media: MediaInfo) -> list[str]:
        if isinstance(media.source, RTSPSource):
            source = validate_rtsp_url(media.source.url)
            return [
                "-rtsp_transport",
                "tcp",
                "-fflags",
                "nobuffer",
                "-flags",
                "low_delay",
                "-max_delay",
                "500000",
                "-rw_timeout",
                str(settings.rtsp_io_timeout_seconds * 1_000_000),
                "-i",
                source.url,
            ]

        source_path = media.source.resolve()
        if not source_path.is_file():
            raise MediaTranscodeValidationError("Plik źródłowy nie jest dostępny.")
        return ["-i", str(source_path)]

    def _run(
        self,
        media: MediaInfo,
        duration_seconds: float,
        output_arguments: list[str],
        on_progress: Callable[[int, str], None] | None = None,
    ) -> None:
        arguments = [
            settings.ffmpeg_binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-n",
            "-progress",
            "pipe:1",
            *self._input_arguments(media),
            "-t",
            f"{duration_seconds:.6f}",
            *output_arguments,
        ]
        timeout_seconds = (
            duration_seconds + settings.rtsp_io_timeout_seconds
            if isinstance(media.source, RTSPSource)
            else duration_seconds * 3 + 30
        )
        try:
            process = subprocess.Popen(
                arguments,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except FileNotFoundError as error:
            raise MediaToolUnavailable("Nie znaleziono programu FFmpeg.") from error
        if process.stdout is None or process.stderr is None:
            process.kill()
            raise MediaTranscodeError("Nie można odczytać postępu FFmpeg.")

        elapsed_start = time.monotonic()
        completed_seconds = 0.0
        try:
            for line in process.stdout:
                if time.monotonic() - elapsed_start > timeout_seconds:
                    process.kill()
                    raise subprocess.TimeoutExpired(arguments, timeout_seconds)
                key, separator, value = line.strip().partition("=")
                if separator and key in {"out_time_us", "out_time_ms"}:
                    try:
                        if key == "out_time_us":
                            completed_seconds = float(value) / 1_000_000
                        else:
                            completed_seconds = float(value) / 1_000
                    except ValueError:
                        continue
                    ratio = min(1.0, max(0.0, completed_seconds / duration_seconds))
                    if on_progress:
                        on_progress(
                            15 + int(ratio * 80),
                            "Przetwarzanie obrazu" if media.video_codec else "Przetwarzanie audio",
                        )
            stderr = process.stderr.read()
            process.wait(timeout=max(1, timeout_seconds))
        except subprocess.TimeoutExpired:
            process.kill()
            raise MediaTranscodeError(
                "FFmpeg przekroczył limit czasu operacji."
            ) from None
        if process.returncode != 0:
            raise MediaTranscodeError(
                f"FFmpeg zakończył pracę błędem (kod {process.returncode})."
                + (f" {stderr.strip()}" if stderr.strip() else "")
            )

    @staticmethod
    def _output_path(path: str | Path, expected_suffix: str | None = None) -> Path:
        output_path = Path(path).expanduser().resolve()
        if expected_suffix is not None and output_path.suffix.casefold() != expected_suffix:
            raise MediaTranscodeValidationError(
                f"Plik wynikowy musi mieć rozszerzenie {expected_suffix}."
            )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise MediaTranscodeValidationError("Plik wynikowy już istnieje.")
        return output_path

    def transcode(
        self,
        media: MediaInfo,
        output_path: str | Path,
        *,
        video_codec: Literal["h264", "h265"] = "h264",
        duration_seconds: float | None = None,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> Path:
        """Konwertuje wideo do MP4/MOV z kodekiem H.264 lub H.265."""
        if media.video_codec is None:
            raise MediaTranscodeValidationError("Źródło nie zawiera ścieżki wideo.")
        if video_codec not in {"h264", "h265"}:
            raise MediaTranscodeValidationError("Nieobsługiwany kodek wyjściowy.")

        output_suffix = Path(output_path).suffix.casefold()
        if output_suffix not in {".mp4", ".mov"}:
            raise MediaTranscodeValidationError("Format wyjściowy musi być MP4 lub MOV.")
        duration = self._duration(media, duration_seconds)
        output = self._output_path(output_path)
        if isinstance(media.source, Path) and output == media.source.resolve():
            raise MediaTranscodeValidationError("Plik wynikowy nie może nadpisać źródła.")

        encoder = "libx264" if video_codec == "h264" else "libx265"
        output_arguments = [
            "-map",
            "0:v:0",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
        ]
        if media.audio_codec is not None:
            output_arguments.extend(["-map", "0:a:0?", "-c:a", "aac"])
        else:
            output_arguments.append("-an")
        if output.suffix.casefold() == ".mp4":
            output_arguments.extend(["-movflags", "+faststart"])
        output_arguments.append(str(output))

        self._run(media, duration, output_arguments, on_progress)
        return output

    def extract_audio(
        self,
        media: MediaInfo,
        output_path: str | Path,
        *,
        duration_seconds: float | None = None,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> Path:
        """Eksportuje pierwszą ścieżkę audio do pliku MP3."""
        if media.audio_codec is None:
            raise MediaTranscodeValidationError("Źródło nie zawiera ścieżki audio.")
        duration = self._duration(media, duration_seconds)
        output = self._output_path(output_path, expected_suffix=".mp3")
        if isinstance(media.source, Path) and output == media.source.resolve():
            raise MediaTranscodeValidationError("Plik wynikowy nie może nadpisać źródła.")

        self._run(
            media,
            duration,
            [
                "-map",
                "0:a:0",
                "-vn",
                "-c:a",
                "libmp3lame",
                "-q:a",
                "2",
                str(output),
            ],
            on_progress,
        )
        return output

    def mux_original_audio(
        self,
        silent_video_path: str | Path,
        original_media_path: str | Path,
        output_path: str | Path,
        *,
        duration_seconds: float,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> Path:
        """Łączy zamaskowane wideo ze ścieżką audio oryginalnego pliku."""
        silent_video = Path(silent_video_path).expanduser().resolve()
        original_media = Path(original_media_path).expanduser().resolve()
        if not silent_video.is_file() or not original_media.is_file():
            raise MediaTranscodeValidationError(
                "Nie znaleziono pliku wideo lub źródłowego audio."
            )
        if (
            not math.isfinite(duration_seconds)
            or duration_seconds <= 0
            or duration_seconds > settings.max_media_duration_seconds
        ):
            raise MediaTranscodeValidationError(
                "Czas łączenia musi mieścić się w zakresie do 30 minut."
            )

        output = self._output_path(output_path, expected_suffix=".mp4")
        if output in {silent_video, original_media}:
            raise MediaTranscodeValidationError(
                "Plik wynikowy nie może nadpisać źródła."
            )
        if on_progress:
            on_progress(92, "Łączenie oryginalnej ścieżki audio")

        arguments = [
            settings.ffmpeg_binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-n",
            "-i",
            str(silent_video),
            "-i",
            str(original_media),
            "-map",
            "0:v:0",
            "-map",
            "1:a?",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-t",
            f"{duration_seconds:.6f}",
            "-movflags",
            "+faststart",
            str(output),
        ]
        try:
            result = subprocess.run(
                arguments,
                capture_output=True,
                check=False,
                text=True,
                timeout=duration_seconds * 3 + 30,
            )
        except FileNotFoundError as error:
            output.unlink(missing_ok=True)
            raise MediaToolUnavailable("Nie znaleziono programu FFmpeg.") from error
        except subprocess.TimeoutExpired:
            output.unlink(missing_ok=True)
            raise MediaTranscodeError(
                "FFmpeg przekroczył limit czasu operacji."
            ) from None

        if result.returncode != 0:
            output.unlink(missing_ok=True)
            raise MediaTranscodeError(
                f"FFmpeg zakończył pracę błędem (kod {result.returncode})."
                + (f" {result.stderr.strip()}" if result.stderr.strip() else "")
            )
        if on_progress:
            on_progress(98, "Zapisywanie pliku wynikowego")
        return output

    def extract_frames(
        self,
        media: MediaInfo,
        output_directory: str | Path,
        *,
        frames_per_second: float = 1.0,
        max_frames: int = 1800,
        duration_seconds: float | None = None,
    ) -> list[Path]:
        """Zapisuje próbki klatek jako JPEG w katalogu wynikowym."""
        if media.video_codec is None:
            raise MediaTranscodeValidationError("Źródło nie zawiera ścieżki wideo.")
        if (
            not math.isfinite(frames_per_second)
            or frames_per_second <= 0
            or frames_per_second > 30
            or max_frames < 1
            or max_frames > 10000
        ):
            raise MediaTranscodeValidationError("Nieprawidłowe parametry ekstrakcji klatek.")

        duration = self._duration(media, duration_seconds)
        output_dir = Path(output_directory).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        output_pattern = output_dir / "frame-%06d.jpg"
        self._run(
            media,
            duration,
            [
                "-vf",
                f"fps={frames_per_second:.6g}",
                "-frames:v",
                str(max_frames),
                "-an",
                "-q:v",
                "2",
                str(output_pattern),
            ],
        )
        frames = sorted(output_dir.glob("frame-*.jpg"))
        if not frames:
            raise MediaTranscodeError("FFmpeg nie wyeksportował żadnych klatek.")
        return frames


def ffmpeg_command() -> list[str]:
    return [settings.ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-nostdin", "-n"]


def run_ffmpeg(arguments: list[str], *, timeout: float, stage: str) -> None:
    try:
        subprocess.run(
            [*ffmpeg_command(), *arguments], stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=timeout, check=True,
        )
    except FileNotFoundError as error:
        raise MediaToolUnavailable("Nie znaleziono programu FFmpeg.") from error
    except subprocess.TimeoutExpired:
        raise MediaTranscodeError(f"FFmpeg przekroczył czas operacji {stage}.") from None
    except subprocess.CalledProcessError as error:
        raise MediaTranscodeError(f"FFmpeg nie ukończył operacji {stage} (kod {error.returncode}).") from None
