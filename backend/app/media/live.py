"""Przechwytywanie krótkich fragmentów RTSP i publikacja z ich oryginalnym taktem."""

import csv
import subprocess
import time
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlsplit

import av

from app.config import settings
from app.media.loader import MediaToolUnavailable, RTSPSource
from app.media.transcoder import MediaTranscodeError, ffmpeg_command, run_ffmpeg


def capture_segments(
    source: RTSPSource, directory: Path, duration: int
) -> Iterator[tuple[Path, float, float]]:
    interval = settings.rtsp_segment_seconds
    playlist = directory / "segments.csv"
    arguments = [
        *ffmpeg_command(),
        "-rtsp_transport",
        "tcp",
        "-timeout",
        str(settings.rtsp_io_timeout_seconds * 1_000_000),
        "-allowed_media_types",
        "video+audio",
        "-analyzeduration",
        "750000",
        "-probesize",
        "262144",
        "-codec_whitelist",
        "h264,hevc,aac,mp3,mp2,opus,pcm_mulaw,pcm_alaw,pcm_s16be,pcm_s16le",
        "-i",
        source.url,
        "-t",
        str(duration),
        "-map",
        "0:V:0",
        "-map",
        "0:a:0?",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-vf",
        f"fps={settings.rtsp_fps}",
        "-pix_fmt",
        "yuv420p",
        "-force_key_frames",
        f"expr:gte(t,n_forced*{interval})",
        "-threads",
        str(settings.inference_threads),
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-f",
        "segment",
        "-segment_time",
        str(interval),
        "-reset_timestamps",
        "1",
        "-segment_list",
        str(playlist),
        "-segment_list_type",
        "csv",
        str(directory / "input-%04d.mp4"),
    ]
    try:
        process = subprocess.Popen(
            arguments, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except FileNotFoundError as error:
        raise MediaToolUnavailable("Nie znaleziono programu FFmpeg.") from error

    capture_started = time.monotonic()
    delivered, total_bytes = 0, 0
    try:
        while True:
            status = process.poll()
            if playlist.exists():
                lines = playlist.read_text(encoding="utf-8").splitlines(keepends=True)
                complete = [line for line in lines if line.endswith("\n")]
                for name, start, end in csv.reader(complete[delivered:]):
                    path = directory / Path(name).name
                    total_bytes += path.stat().st_size
                    if total_bytes > settings.max_upload_size_bytes:
                        raise MediaTranscodeError(
                            "Zapis RTSP przekroczył dopuszczalny rozmiar."
                        )
                    delivered += 1
                    yield path, float(start), float(end)
            if status is not None:
                if status or not delivered:
                    raise MediaTranscodeError("Nie ukończono przechwytywania RTSP.")
                break
            if (
                time.monotonic() - capture_started
                > duration + settings.rtsp_io_timeout_seconds
            ):
                raise MediaTranscodeError(
                    "Przechwytywanie RTSP przekroczyło limit czasu."
                )
            time.sleep(0.08)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def join_segments(segments: list[Path], output: Path, duration: float) -> None:
    playlist = output.with_suffix(".concat")
    playlist.write_text(
        "".join(f"file '{item.name}'\n" for item in segments), encoding="utf-8"
    )
    run_ffmpeg(
        [
            "-f",
            "concat",
            "-safe",
            "1",
            "-i",
            str(playlist),
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(output),
        ],
        timeout=max(30, duration * 2),
        stage="łączenie fragmentów RTSP",
    )


class RtspPublisher:
    """Przekaźnik przetworzonych pakietów, wysyłanych według czasu dekodowania."""

    def __init__(self, base_url: str, job_id: str) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"rtsp", "rtsps"}
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
        ):
            raise MediaTranscodeError("Nieprawidłowa konfiguracja RTSP_OUTPUT_URL.")
        self.url = base_url.rstrip("/") + "/" + job_id
        self.output = None
        self.tracks = {}
        self.offset = Fraction(0)
        self.ends = {}

    def send(self, path: Path, *, capture_started: float, fragment_start: float) -> int:
        try:
            with av.open(str(path)) as segment:
                inputs = [*segment.streams.video[:1], *segment.streams.audio[:1]]
                if self.output is None:
                    self.output = av.open(
                        self.url,
                        "w",
                        format="rtsp",
                        options={"rtsp_transport": "tcp", "rw_timeout": "5000000"},
                        timeout=(5.0, 5.0),
                    )
                    self.tracks = {
                        track.type: self.output.add_stream_from_template(track)
                        for track in inputs
                    }
                    self.output.start_encoding()
                    time.sleep(0.6)

                shifts = {}
                first_dts = None
                start = time.monotonic()
                delay = start - capture_started - fragment_start
                if delay > 15:
                    raise MediaTranscodeError(
                        "Opóźnienie publikacji RTSP przekroczyło 15 sekund."
                    )

                for packet in segment.demux(*inputs):
                    if packet.dts is None or packet.pts is None:
                        continue
                    kind, clock = packet.stream.type, packet.time_base
                    source_time = packet.dts * clock
                    if first_dts is None:
                        first_dts = source_time
                    wait = start + float(source_time - first_dts) - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    if kind not in shifts:
                        minimum = max(
                            self.ends.get(kind, Fraction(0)), self.offset + source_time
                        )
                        shifts[kind] = round((minimum - source_time) / clock)
                    packet.dts += shifts[kind]
                    packet.pts += shifts[kind]
                    self.ends[kind] = (packet.dts + max(1, packet.duration)) * clock
                    packet.stream, packet.time_base = self.tracks[kind], clock
                    self.output.mux(packet)
                self.offset += Fraction(segment.duration or 0, av.time_base)
                return round(delay * 1000)
        except (OSError, av.FFmpegError, ValueError, KeyError):
            raise MediaTranscodeError(
                "Publikacja strumienia RTSP nie powiodła się."
            ) from None

    def close(self) -> None:
        if self.output is not None:
            try:
                self.output.close()
            except (OSError, av.FFmpegError):
                pass
