"""Pomiar recall i WER na niezależnym, ręcznie oznaczonym zbiorze."""

import argparse
import json
import os
import sys
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
TARGETS = {"face_recall": 0.97, "plate_recall": 0.95, "text_recall": 0.95, "wer": 0.90}


def matched_boxes(expected, detected, threshold: float) -> int:
    from app.ai.face_tracker import FaceTracker

    pairs = sorted(
        (FaceTracker._iou(truth, found), left, right)
        for left, truth in enumerate(expected)
        for right, found in enumerate(detected)
    )
    used_truth, used_found = set(), set()
    for score, left, right in reversed(pairs):
        if score < threshold:
            break
        if left not in used_truth and right not in used_found:
            used_truth.add(left)
            used_found.add(right)
    return len(used_truth)


def word_edits(reference: list[str], transcription: list[str]) -> int:
    previous = list(range(len(transcription) + 1))
    for row, expected in enumerate(reference, 1):
        current = [row]
        for index, found in enumerate(transcription, 1):
            current.append(
                min(
                    previous[index] + 1,
                    current[-1] + 1,
                    previous[index - 1] + int(expected != found),
                )
            )
        previous = current
    return previous[-1]


def evaluate(dataset: Path) -> tuple[dict[str, float], dict[str, int]]:
    from app.ai.audio import WORD, read_mono, transcribe
    from app.ai.face_tracker import FaceBox
    from app.ai.vision import _text, _yolo, model_path
    from app.config import settings
    from app.crypto_retention.media_cipher import working_directory

    cv2.setNumThreads(settings.inference_threads)
    data = json.loads(dataset.read_text(encoding="utf-8"))
    detectors = {
        "face": _yolo(model_path("face.onnx"), 0.28),
        "plate": _yolo(model_path("plate.onnx"), 0.30),
        "text": _text(model_path("text.onnx")),
    }
    positives, hits = dict.fromkeys(detectors, 0), dict.fromkeys(detectors, 0)
    for item in data["images"]:
        image = cv2.imread(str(dataset.parent / item["file"]))
        if image is None:
            raise ValueError(f"Nie można otworzyć klatki {item['file']}.")
        for key, detector in detectors.items():
            if key not in item:
                continue
            expected = [FaceBox(*bounds, 1.0) for bounds in item[key]]
            positives[key] += len(expected)
            hits[key] += matched_boxes(expected, detector.detect(image), 0.5)
    words, edits = 0, 0
    for item in data["audio"]:
        if item["language"] not in {"pl", "en"}:
            raise ValueError("Podaj język pl lub en.")
        reference = WORD.findall(item["transcript"].casefold())
        with working_directory() as work:
            pcm = read_mono(dataset.parent / item["file"], work)
            transcript = [word.text for word in transcribe(pcm, item["language"])]
            del pcm
        edits += word_edits(reference, transcript)
        words += len(reference)
    if not all(positives.values()) or not words:
        raise ValueError("Każda kategoria wymaga danych referencyjnych.")
    metrics = {f"{key}_recall": hits[key] / count for key, count in positives.items()}
    return {**metrics, "wer": edits / words}, {**positives, "reference_words": words}


def measured_kpis() -> dict[str, float]:
    return evaluate(Path(os.environ["BENCHMARK_DATASET"]))[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    args = parser.parse_args()
    metrics, counts = evaluate(args.dataset)
    passed = {
        key: value <= TARGETS[key] if key == "wer" else value >= TARGETS[key]
        for key, value in metrics.items()
    }
    print(
        json.dumps(
            {
                "metrics": metrics,
                "targets": TARGETS,
                "samples": counts,
                "passed": passed,
            },
            indent=2,
        )
    )
    sys.exit(0 if all(passed.values()) else 1)
