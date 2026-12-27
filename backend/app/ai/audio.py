"""Whisper PL/EN, modyfikacja głosu i weryfikacja mowy reportera."""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np
import sherpa_onnx
from faster_whisper import WhisperModel

from app.ai.face_tracker import AIResourceUnavailable
from app.ai.vision import model_path
from app.config import settings
from app.media.transcoder import run_ffmpeg

ASR_RATE = 16000
OUTPUT_RATE = 48000
WORD = re.compile(r"[^\W_]+", re.UNICODE)
LOCAL_AUDIO_INPUT = [
    "-protocol_whitelist",
    "file,pipe",
    "-format_whitelist",
    "wav,mp3,mov,mp4,m4a,3gp,3g2,mj2",
]


@dataclass(frozen=True)
class TimedWord:
    text: str
    start: float
    end: float


@dataclass(frozen=True)
class AudioOutput:
    path: Path
    removed_words: int
    recognized_words: int
    reporter_milliseconds: int


@lru_cache(maxsize=2)
def _whisper(path: Path) -> WhisperModel:
    return WhisperModel(
        str(path),
        device="cpu",
        compute_type="int8",
        cpu_threads=settings.inference_threads,
        local_files_only=True,
    )


def transcribe(samples: np.ndarray, language: str) -> list[TimedWord]:
    try:
        model = _whisper(model_path("whisper-tiny"))
        segments, _ = model.transcribe(
            samples,
            language=language,
            beam_size=1,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 350},
            condition_on_previous_text=False,
        )
        return [
            TimedWord(token, word.start, word.end)
            for segment in segments
            for word in segment.words or ()
            for token in WORD.findall(word.word.casefold())
        ]
    except (RuntimeError, ValueError, OSError) as error:
        if isinstance(error, AIResourceUnavailable):
            raise
        raise AIResourceUnavailable(
            "Nie udało się uruchomić transkrypcji Whisper."
        ) from error


@lru_cache(maxsize=2)
def _speaker(path: Path):
    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(path), num_threads=settings.inference_threads
    )
    if not config.validate():
        raise AIResourceUnavailable("Nie można uruchomić modelu weryfikacji głosu.")
    return sherpa_onnx.SpeakerEmbeddingExtractor(config)


def speaker_embedding(samples: np.ndarray) -> np.ndarray | None:
    if len(samples) < ASR_RATE * 1.2 or np.sqrt(np.mean(np.square(samples))) < 0.005:
        return None
    model = _speaker(model_path("speaker.onnx"))
    stream = model.create_stream()
    stream.accept_waveform(ASR_RATE, samples)
    stream.input_finished()
    if not model.is_ready(stream):
        return None
    vector = np.asarray(model.compute(stream), dtype=np.float32)
    norm = np.linalg.norm(vector)
    return vector / norm if np.isfinite(norm) and norm else None


@lru_cache(maxsize=2)
def _diarizer(model: Path, speaker: Path):
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(model)
            ),
            num_threads=settings.inference_threads,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(speaker), num_threads=1
        ),
        clustering=sherpa_onnx.FastClusteringConfig(threshold=0.5),
        min_duration_on=0.28,
        min_duration_off=0.15,
    )
    if not config.validate():
        raise AIResourceUnavailable("Nie można uruchomić diarizacji.")
    return sherpa_onnx.OfflineSpeakerDiarization(config)


_diarization_lock = Lock()


def _solo_regions(
    start: float, end: float, segments, speaker: int
) -> list[tuple[float, float]]:
    regions = []
    for other in segments:
        if (
            other.speaker == speaker
            or other.end + 0.10 <= start
            or other.start - 0.10 >= end
        ):
            continue
        if other.start - 0.10 > start:
            regions.append((start, other.start - 0.10))
        start = max(start, other.end + 0.10)
    if start < end:
        regions.append((start, end))
    return regions


def _reporter_intervals(
    samples: np.ndarray, references: tuple[tuple[float, ...], ...]
) -> list[tuple[float, float]]:
    if not references or len(samples) < ASR_RATE * 1.2:
        return []
    model = _diarizer(model_path("diarization.onnx"), model_path("speaker.onnx"))
    verified = []
    for offset in range(0, len(samples), 60 * ASR_RATE):
        window = samples[offset : offset + 60 * ASR_RATE]
        with _diarization_lock:
            segments = model.process(window).sort_by_start_time()
        for segment in segments:
            start = max(0.0, segment.start + 0.10)
            end = min(len(window) / ASR_RATE, segment.end - 0.10)
            for left, right in _solo_regions(start, end, segments, segment.speaker):
                for begin in np.arange(left, right, 4.0):
                    stop = min(begin + 4.0, right)
                    embedding = speaker_embedding(
                        window[round(begin * ASR_RATE) : round(stop * ASR_RATE)]
                    )
                    if (
                        embedding is not None
                        and max(float(np.dot(embedding, ref)) for ref in references)
                        >= 0.67
                    ):
                        verified.append(
                            (
                                float(begin + offset / ASR_RATE),
                                float(stop + offset / ASR_RATE),
                            )
                        )
    return verified


def _redactions(
    words: list[TimedWord], terms: tuple[str, ...], reporter: list[tuple[float, float]]
) -> tuple[list[tuple[float, float]], int]:
    patterns = sorted(
        {tuple(WORD.findall(term.casefold())) for term in terms} - {()},
        key=len,
        reverse=True,
    )
    if not patterns:
        return [], 0
    intervals, count, index, reporter_index = [], 0, 0, 0
    while index < len(words):
        for pattern in patterns:
            chunk = words[index : index + len(pattern)]
            if tuple(word.text for word in chunk) != pattern:
                continue
            if any(
                right.start - left.end > 0.5 for left, right in zip(chunk, chunk[1:])
            ):
                continue
            start, end = chunk[0].start, chunk[-1].end
            while reporter_index < len(reporter) and reporter[reporter_index][1] < end:
                reporter_index += 1
            protected = (
                reporter_index < len(reporter) and reporter[reporter_index][0] <= start
            )
            if not protected:
                intervals.append((max(0.0, start - 0.07), end + 0.08))
                count += len(chunk)
            index += len(chunk)
            break
        else:
            index += 1
    return intervals, count


def read_mono(
    source: Path, directory: Path, *, limit_seconds: float | None = None
) -> np.ndarray:
    raw = directory / "mono.f32"
    args = [*LOCAL_AUDIO_INPUT, "-i", str(source), "-map", "0:a:0", "-vn", "-sn", "-dn"]
    if limit_seconds is not None:
        args += ["-t", str(limit_seconds)]
    run_ffmpeg(
        [
            *args,
            "-af",
            "aresample=16000:async=1:first_pts=0",
            "-ac",
            "1",
            "-f",
            "f32le",
            str(raw),
        ],
        timeout=90,
        stage="odczyt ścieżki mowy",
    )
    return (
        np.memmap(raw, dtype="<f4", mode="r")
        if raw.stat().st_size
        else np.empty(0, np.float32)
    )


def _restore_reporter(
    target: np.memmap, original: np.memmap, start: float, end: float
) -> None:
    left, right = round(start * OUTPUT_RATE), min(len(target), round(end * OUTPUT_RATE))
    if right <= left:
        return
    fade = min(round(0.025 * OUTPUT_RATE), (right - left) // 2)
    for region, ratio in (
        (slice(left, left + fade), np.linspace(0, 1, fade)[:, None]),
        (slice(right - fade, right), np.linspace(1, 0, fade)[:, None]),
    ):
        target[region] = target[region] * (1 - ratio) + original[region] * ratio
    target[left + fade : right - fade] = original[left + fade : right - fade]


def process_audio(
    source: Path,
    directory: Path,
    *,
    language: str,
    removed_terms: tuple[str, ...],
    voice_references: tuple[tuple[float, ...], ...],
    duration: float,
) -> AudioOutput:
    mono = read_mono(source, directory)
    words = transcribe(mono, language) if len(mono) else []
    reporter = _reporter_intervals(mono, voice_references)
    redactions, removed = _redactions(words, removed_terms, reporter)
    del mono
    original_path, modified_path = (
        directory / "original.s16",
        directory / "modified.s16",
    )
    limit = max(30, duration * 2)
    run_ffmpeg(
        [
            *LOCAL_AUDIO_INPUT,
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-af",
            "aresample=48000:async=1:first_pts=0",
            "-ac",
            "2",
            "-f",
            "s16le",
            str(original_path),
        ],
        timeout=limit,
        stage="dekodowanie audio",
    )
    frames = original_path.stat().st_size // 4
    if not frames:
        raise AIResourceUnavailable("Ścieżka audio jest pusta.")
    run_ffmpeg(
        [
            "-f",
            "s16le",
            "-ar",
            str(OUTPUT_RATE),
            "-ac",
            "2",
            "-i",
            str(original_path),
            "-af",
            f"asetrate=33600,aresample=48000,atempo=1.4285714,apad,atrim=end_sample={frames}",
            "-f",
            "s16le",
            str(modified_path),
        ],
        timeout=limit,
        stage="modyfikacja głosu",
    )
    original = np.memmap(original_path, dtype="<i2", mode="r", shape=(frames, 2))
    modified = np.memmap(modified_path, dtype="<i2", mode="r+", shape=(frames, 2))
    for start, end in reporter:
        _restore_reporter(modified, original, start, end)
    for start, end in redactions:
        modified[round(start * OUTPUT_RATE) : round(end * OUTPUT_RATE)] = 0
    modified.flush()
    del modified, original
    return AudioOutput(
        modified_path,
        removed,
        len(words),
        round(sum(b - a for a, b in reporter) * 1000),
    )
