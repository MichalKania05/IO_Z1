"""Transkodowanie oraz ekstrakcja klatek i ścieżek audio przez FFmpeg."""

import math
import subprocess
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
    ) -> None:
        arguments = [
            settings.ffmpeg_binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-n",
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
            result = subprocess.run(
                arguments,
                capture_output=True,
                check=False,
                text=True,
                timeout=timeout_seconds,
            )
        except FileNotFoundError as error:
            raise MediaToolUnavailable("Nie znaleziono programu FFmpeg.") from error
        except subprocess.TimeoutExpired:
            raise MediaTranscodeError(
                "FFmpeg przekroczył limit czasu operacji."
            ) from None

        if result.returncode != 0:
            raise MediaTranscodeError(
                f"FFmpeg zakończył pracę błędem (kod {result.returncode})."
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

        self._run(media, duration, output_arguments)
        return output

    def extract_audio(
        self,
        media: MediaInfo,
        output_path: str | Path,
        *,
        duration_seconds: float | None = None,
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
        )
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
