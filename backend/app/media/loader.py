"""Wczytywanie oraz walidacja plików i skonfigurowanych źródeł RTSP."""

import json
import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeAlias
from urllib.parse import urlsplit

from app.config import settings


class MediaLoadError(Exception):
    """Nie udało się odczytać ani zweryfikować wejściowego medium."""


class MediaValidationError(MediaLoadError):
    """Wejście nie spełnia wymagań dotyczących formatu lub parametrów."""


class MediaToolUnavailable(MediaLoadError):
    """Wymagany program FFprobe nie jest dostępny."""


@dataclass(frozen=True)
class RTSPSource:
    """Adres RTSP zweryfikowany względem listy dozwolonych hostów."""

    url: str = field(repr=False)
    host: str


MediaSource: TypeAlias = Path | RTSPSource


@dataclass(frozen=True)
class MediaInfo:
    """Metadane zweryfikowanego pliku lub strumienia."""

    source: MediaSource = field(repr=False)
    container: str
    duration_seconds: float | None
    video_codec: str | None
    audio_codec: str | None
    width: int | None
    height: int | None


def validate_rtsp_url(url: str) -> RTSPSource:
    """Weryfikuje schemat i ścisłą listę hostów bez nawiązywania połączenia."""
    if not settings.rtsp_enabled:
        raise MediaValidationError("Obsługa strumieni RTSP jest wyłączona.")
    if not url or any(ord(character) <= 0x20 for character in url):
        raise MediaValidationError("Niepoprawny adres RTSP.")

    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError as error:
        raise MediaValidationError("Niepoprawny adres RTSP.") from error

    if (
        parsed.scheme.lower() not in {"rtsp", "rtsps"}
        or host is None
        or not parsed.path
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise MediaValidationError(
            "Adres musi być RTSP bez osadzonych danych logowania."
        )

    normalized_host = host.casefold()
    if ":" in normalized_host:
        normalized_host = f"[{normalized_host}]"
    authority = (
        normalized_host if port is None else f"{normalized_host}:{port}"
    )
    allowed_hosts = {
        allowed_host.strip().casefold()
        for allowed_host in settings.rtsp_allowed_hosts
    }
    if not allowed_hosts or authority not in allowed_hosts:
        raise MediaValidationError("Host RTSP nie znajduje się na liście dozwolonych.")

    return RTSPSource(url=url, host=host)


def _run_ffprobe(source: MediaSource) -> dict[str, object]:
    arguments = [
        settings.ffprobe_binary,
        "-hide_banner",
        "-v",
        "error",
    ]
    if isinstance(source, RTSPSource):
        validated_source = validate_rtsp_url(source.url)
        arguments.extend(
            [
                "-rtsp_transport",
                "tcp",
                "-rw_timeout",
                str(settings.rtsp_io_timeout_seconds * 1_000_000),
            ]
        )
        input_value = validated_source.url
    else:
        arguments.extend(["-protocol_whitelist", "file,pipe", "-format_whitelist", "mp3,mov,mp4,m4a,3gp,3g2,mj2"])
        input_value = str(source)

    arguments.extend(["-show_format", "-show_streams", "-of", "json", input_value])
    try:
        result = subprocess.run(
            arguments,
            capture_output=True,
            check=False,
            text=True,
            timeout=(
                settings.rtsp_io_timeout_seconds
                if isinstance(source, RTSPSource)
                else 60
            ),
        )
    except FileNotFoundError as error:
        raise MediaToolUnavailable("Nie znaleziono programu FFprobe.") from error
    except subprocess.TimeoutExpired:
        raise MediaLoadError("Odczyt medium przekroczył limit czasu.") from None

    if result.returncode != 0:
        raise MediaLoadError("FFprobe nie mógł odczytać medium.")
    try:
        probe_result = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise MediaLoadError("FFprobe zwrócił niepoprawne metadane.") from error
    if not isinstance(probe_result, dict):
        raise MediaLoadError("FFprobe zwrócił nieoczekiwany format metadanych.")
    return probe_result


def _stream_list(probe_result: dict[str, object]) -> list[dict[str, object]]:
    raw_streams = probe_result.get("streams")
    if not isinstance(raw_streams, list):
        raise MediaValidationError("Medium nie zawiera listy ścieżek.")
    return [stream for stream in raw_streams if isinstance(stream, dict)]


def _duration_seconds(
    probe_result: dict[str, object],
    streams: list[dict[str, object]],
    *,
    required: bool,
) -> float | None:
    raw_durations: list[object] = []
    format_data = probe_result.get("format")
    if isinstance(format_data, dict):
        raw_durations.append(format_data.get("duration"))
    raw_durations.extend(stream.get("duration") for stream in streams)

    durations: list[float] = []
    for raw_duration in raw_durations:
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(duration) and duration > 0:
            durations.append(duration)

    if not durations:
        if required:
            raise MediaValidationError("Nie można ustalić długości medium.")
        return None
    duration = max(durations)
    if duration > settings.max_media_duration_seconds:
        raise MediaValidationError("Medium przekracza limit 30 minut.")
    return duration


def _codec_name(stream: dict[str, object]) -> str | None:
    codec_name = stream.get("codec_name")
    return codec_name.casefold() if isinstance(codec_name, str) else None


def _validate_and_build_info(
    source: MediaSource,
    probe_result: dict[str, object],
    extension: str | None,
) -> MediaInfo:
    streams = _stream_list(probe_result)
    format_data = probe_result.get("format")
    if not isinstance(format_data, dict):
        raise MediaValidationError("Brak informacji o kontenerze medium.")
    format_names = format_data.get("format_name")
    if not isinstance(format_names, str):
        raise MediaValidationError("Nie można ustalić kontenera medium.")
    container_names = {name.strip().casefold() for name in format_names.split(",")}

    if extension == ".mp3":
        if "mp3" not in container_names:
            raise MediaValidationError("Plik z rozszerzeniem MP3 nie jest strumieniem MP3.")
    elif extension is not None and not container_names.intersection(
        {"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}
    ):
        raise MediaValidationError("Obsługiwane kontenery wideo to MP4 i MOV.")

    video_streams = [
        stream for stream in streams if stream.get("codec_type") == "video"
        and not (isinstance(stream.get("disposition"), dict) and stream["disposition"].get("attached_pic"))
    ]
    audio_streams = [
        stream for stream in streams if stream.get("codec_type") == "audio"
    ]

    video_codec: str | None = None
    width: int | None = None
    height: int | None = None
    if extension == ".mp3":
        if not audio_streams or _codec_name(audio_streams[0]) != "mp3":
            raise MediaValidationError("Plik MP3 nie zawiera obsługiwanej ścieżki audio.")
    elif video_streams:
        raw_codec = _codec_name(video_streams[0])
        video_codec = "h265" if raw_codec == "hevc" else raw_codec
        if video_codec not in settings.supported_video_codecs:
            raise MediaValidationError("Obsługiwane kodeki wideo to H.264 i H.265.")

        raw_width = video_streams[0].get("width")
        raw_height = video_streams[0].get("height")
        if not isinstance(raw_width, int) or not isinstance(raw_height, int):
            raise MediaValidationError("Nie można ustalić rozdzielczości wideo.")
        width, height = raw_width, raw_height
        if (
            max(width, height) < settings.min_video_width
            or min(width, height) < settings.min_video_height
            or max(width, height) > settings.max_video_width
            or min(width, height) > settings.max_video_height
        ):
            raise MediaValidationError(
                "Rozdzielczość wideo musi mieścić się w zakresie 720p–4K."
            )
    elif extension is not None:
        raise MediaValidationError("Kontener MP4/MOV nie zawiera ścieżki wideo.")
    elif not audio_streams:
        raise MediaValidationError("Strumień RTSP nie zawiera ścieżki audio ani wideo.")

    audio_codec = _codec_name(audio_streams[0]) if audio_streams else None

    duration = _duration_seconds(
        probe_result,
        streams,
        required=extension is not None,
    )
    return MediaInfo(
        source=source,
        container="rtsp" if extension is None else extension.lstrip("."),
        duration_seconds=duration,
        video_codec=video_codec,
        audio_codec=audio_codec,
        width=width,
        height=height,
    )


def load_file(path: str | Path) -> MediaInfo:
    """Sprawdza lokalny plik MP4, MOV lub MP3 i zwraca jego metadane."""
    media_path = Path(path).expanduser().resolve()
    if not media_path.is_file():
        raise MediaValidationError("Wskazana ścieżka nie jest plikiem.")

    extension = media_path.suffix.casefold()
    supported_extensions = {
        f".{item.casefold().lstrip('.')}" for item in settings.supported_file_extensions
    }
    if extension not in supported_extensions:
        raise MediaValidationError("Obsługiwane rozszerzenia to MP4, MOV i MP3.")

    return _validate_and_build_info(media_path, _run_ffprobe(media_path), extension)


def load_rtsp(url: str) -> MediaInfo:
    """Weryfikuje dozwolony strumień RTSP i odczytuje jego parametry w limicie czasu."""
    source = validate_rtsp_url(url)
    probe_result = _run_ffprobe(source)
    return _validate_and_build_info(source, probe_result, None)
