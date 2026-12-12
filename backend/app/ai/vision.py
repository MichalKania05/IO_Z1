"""YOLOv8, detekcja i rozpoznawanie napisów oraz weryfikacja wzorca twarzy."""

import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path
from threading import Lock

import cv2
import numpy as np
import onnxruntime as ort

from app.ai.face_tracker import AIResourceUnavailable, FaceBox, FaceTracker
from app.config import settings
from app.media.reporter_id import ReporterIdentityRegistry
from app.models import PseudonymizationCategory as Category


def model_path(name: str) -> Path:
    path = settings.model_directory / name
    if not path.exists():
        raise AIResourceUnavailable(
            f"Brakuje modelu {name}. Uruchom python scripts/setup.py models."
        )
    return path


def bounded_box(
    coordinates, shape: tuple[int, ...], score: float, margin: float = 0
) -> FaceBox | None:
    x1, y1, x2, y2 = coordinates
    width, height = x2 - x1, y2 - y1
    image_h, image_w = shape[:2]
    left, top = max(0, int(x1 - width * margin)), max(0, int(y1 - height * margin))
    right = min(image_w, int(np.ceil(x2 + width * margin)))
    bottom = min(image_h, int(np.ceil(y2 + height * margin)))
    if right <= left or bottom <= top:
        return None
    return FaceBox(left, top, right, bottom, score)


class YoloDetector:
    """Dekoduje wyjście jednoklasowego YOLOv8 [1, 5, N]."""

    def __init__(self, model: Path, threshold: float) -> None:
        options = ort.SessionOptions()
        options.intra_op_num_threads = settings.inference_threads
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        try:
            self.session = ort.InferenceSession(
                str(model), sess_options=options, providers=["CPUExecutionProvider"]
            )
        except (RuntimeError, OSError, ValueError) as error:
            raise AIResourceUnavailable(
                f"Nie można uruchomić modelu {model.name}."
            ) from error
        self.input = self.session.get_inputs()[0]
        self.size = (
            self.input.shape[2]
            if isinstance(self.input.shape[2], int)
            else settings.yolo_image_size
        )
        self.threshold = threshold

    def detect(self, image: np.ndarray) -> tuple[FaceBox, ...]:
        height, width = image.shape[:2]
        scale = self.size / max(height, width)
        resized_width, resized_height = (
            max(1, round(width * scale)),
            max(1, round(height * scale)),
        )
        left, top = (self.size - resized_width) // 2, (self.size - resized_height) // 2
        resized = cv2.resize(
            image, (resized_width, resized_height), interpolation=cv2.INTER_LINEAR
        )
        canvas = np.full((self.size, self.size, 3), 114, np.uint8)
        canvas[top : top + resized_height, left : left + resized_width] = resized
        data = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).transpose(2, 0, 1)
        output = self.session.run(
            None,
            {self.input.name: np.ascontiguousarray(data[None], dtype=np.float32) / 255},
        )[0]
        if output.ndim != 3 or output.shape[1] != 5:
            raise AIResourceUnavailable("Oczekiwano jednoklasowego modelu YOLOv8 ONNX.")
        candidates = output[0].T
        candidates = candidates[
            np.isfinite(candidates).all(axis=1) & (candidates[:, 4] >= self.threshold)
        ]
        if not len(candidates):
            return ()
        centers, sizes, scores = candidates[:, :2], candidates[:, 2:4], candidates[:, 4]
        xywh = np.column_stack((centers - sizes / 2, sizes))
        keep = cv2.dnn.NMSBoxes(xywh.tolist(), scores.tolist(), self.threshold, 0.45)
        boxes = []
        for index in keep:
            x, y, w, h = xywh[int(index)]
            coords = (
                (x - left) / scale,
                (y - top) / scale,
                (x + w - left) / scale,
                (y + h - top) / scale,
            )
            box = bounded_box(coords, image.shape, float(scores[int(index)]))
            if box is not None:
                boxes.append(box)
        return tuple(boxes)


class SceneText:
    """Zasłania wykryty napis nawet w przypadku nieczytelnego OCR."""

    def __init__(self, path: Path) -> None:
        self.lock = Lock()
        try:
            self.detector = cv2.dnn_TextDetectionModel_DB(str(path))
            self.detector.setInputParams(
                1 / 255, (640, 384), (123.675, 116.28, 103.53), True
            )
            self.detector.setBinaryThreshold(0.3)
            self.detector.setPolygonThreshold(0.42)
            self.detector.setUnclipRatio(1.8)
            self.detector.setMaxCandidates(300)
        except cv2.error as error:
            raise AIResourceUnavailable(
                "Nie można uruchomić detektora napisów."
            ) from error

    def detect(self, image: np.ndarray) -> tuple[FaceBox, ...]:
        with self.lock:
            polygons, scores = self.detector.detect(image)
        boxes = []
        for polygon, score in zip(polygons, scores):
            x1, y1 = polygon.min(axis=0)
            x2, y2 = polygon.max(axis=0)
            box = bounded_box(
                (x1, y1, x2 + 1, y2 + 1), image.shape, float(np.clip(score, 0, 1))
            )
            if box is not None:
                boxes.append(box)
        return tuple(boxes)

    @staticmethod
    def recognize(
        image: np.ndarray, language: str, regions: tuple[FaceBox, ...]
    ) -> str:
        selected = np.full_like(image, 255)
        for box in regions:
            area = np.s_[box.y1 : box.y2, box.x1 : box.x2]
            selected[area] = image[area]
        h, w = selected.shape[:2]
        if w > 1600:
            selected = cv2.resize(
                selected, (1600, round(h * 1600 / w)), interpolation=cv2.INTER_AREA
            )
        ok, raw = cv2.imencode(".png", selected)
        if not ok:
            raise AIResourceUnavailable("Nie można przygotować klatki do OCR.")
        try:
            result = subprocess.run(
                [
                    settings.tesseract_binary,
                    "stdin",
                    "stdout",
                    "--tessdata-dir",
                    str(model_path("tessdata")),
                    "-l",
                    {"pl": "pol", "en": "eng"}[language],
                    "--psm",
                    "11",
                ],
                input=raw.tobytes(),
                capture_output=True,
                timeout=8,
                check=True,
            )
        except (subprocess.SubprocessError, OSError) as error:
            raise AIResourceUnavailable(
                "OCR wymaga Tesseract oraz pobranych danych językowych."
            ) from error
        return result.stdout.decode("utf-8", errors="replace")


class ReporterPhotoExtractor:
    """YuNet wyznacza położenie cech twarzy, SFace tworzy wektor wzorca."""

    def __init__(
        self, detector: Path | None = None, recognizer: Path | None = None
    ) -> None:
        self.lock = Lock()
        self.detector = (
            cv2.FaceDetectorYN.create(str(detector), "", (320, 320), 0.82)
            if detector
            else None
        )
        self.recognizer = (
            cv2.FaceRecognizerSF.create(str(recognizer), "") if recognizer else None
        )

    def _embeddings(
        self, image: np.ndarray, expected: FaceBox | None = None
    ) -> list[tuple[float, ...]]:
        if self.detector is None:
            return face_embedder()._embeddings(image, expected)
        h, w = image.shape[:2]
        scale = min(1.0, 640 / max(h, w))
        if scale < 1:
            image = cv2.resize(image, (round(w * scale), round(h * scale)))
        with self.lock:
            self.detector.setInputSize((image.shape[1], image.shape[0]))
            _, detections = self.detector.detect(image)
            if detections is None:
                return []
            results = []
            for face in detections:
                if expected is not None:
                    x, y, width, height = face[:4] / scale
                    box = bounded_box((x, y, x + width, y + height), (h, w), 1.0)
                    if box is None or FaceTracker._iou(expected, box) < 0.45:
                        continue
                aligned = self.recognizer.alignCrop(image, face)
                results.append(
                    tuple(map(float, self.recognizer.feature(aligned).ravel()))
                )
            return results

    def embed_box(self, image: np.ndarray, box: FaceBox) -> tuple[float, ...]:
        crop = bounded_box(
            (box.x1, box.y1, box.x2, box.y2), image.shape, box.confidence, 0.35
        )
        if crop is None:
            raise ValueError("Twarz poza obrazem.")
        relative = FaceBox(
            box.x1 - crop.x1, box.y1 - crop.y1, box.x2 - crop.x1, box.y2 - crop.y1, 1
        )
        content = image[crop.y1 : crop.y2, crop.x1 : crop.x2]
        if min(content.shape[:2]) < 36:
            raise ValueError("Twarz jest za mała do weryfikacji.")
        embeddings = self._embeddings(content, relative)
        if len(embeddings) != 1:
            raise ValueError("Brak jednoznacznego regionu.")
        return embeddings[0]

    def extract_face_embeddings(self, image_bytes: bytes) -> list[tuple[float, ...]]:
        image = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("Nieprawidłowy format zdjęcia.")
        return self._embeddings(image)


@lru_cache(maxsize=4)
def _face_embedder(detector: Path, recognizer: Path) -> ReporterPhotoExtractor:
    return ReporterPhotoExtractor(detector, recognizer)


def face_embedder() -> ReporterPhotoExtractor:
    return _face_embedder(model_path("yunet.onnx"), model_path("sface.onnx"))


@lru_cache(maxsize=4)
def _yolo(path: Path, threshold: float) -> YoloDetector:
    return YoloDetector(path, threshold)


@lru_cache(maxsize=2)
def _text(path: Path) -> SceneText:
    return SceneText(path)


class BoxTracker:
    """Kojarzy pola po IoU i podtrzymuje maskę przy braku do dwóch detekcji."""

    def __init__(self) -> None:
        self.tracks: dict[int, tuple[FaceBox, int]] = {}
        self.next_id = 1

    def update(self, boxes: tuple[FaceBox, ...]) -> list[tuple[FaceBox, bool]]:
        pairs = sorted(
            (FaceTracker._iou(previous, box), track_id, index)
            for track_id, (previous, _) in self.tracks.items()
            for index, box in enumerate(boxes)
        )
        used, matched = set(), {}
        for overlap, track_id, index in reversed(pairs):
            if overlap < 0.3:
                break
            if track_id not in used and index not in matched:
                matched[index] = track_id
                used.add(track_id)
        current = []
        following = {}
        for index, box in enumerate(boxes):
            track_id = matched.get(index)
            if track_id is None:
                track_id = self.next_id
                self.next_id += 1
            following[track_id] = (box, 0)
            current.append((box, True))
        for track_id, (previous, missing) in self.tracks.items():
            if track_id not in used and missing < 2:
                following[track_id] = (previous, missing + 1)
                current.append((previous, False))
        self.tracks = following
        return current


class VisualRun:
    """Stan śledzenia i statystyki jednego materiału."""

    def __init__(
        self,
        categories: frozenset[Category],
        registry: ReporterIdentityRegistry | None,
        reporter_id: str | None,
        language: str,
    ) -> None:
        self.face = (
            _yolo(model_path("face.onnx"), 0.28)
            if Category.FACE in categories
            else None
        )
        self.plates = (
            _yolo(model_path("plate.onnx"), 0.30)
            if Category.TXT in categories
            else None
        )
        self.text = (
            _text(model_path("text.onnx")) if Category.TXT in categories else None
        )
        self.identity = face_embedder() if self.face and reporter_id else None
        self.registry = registry
        self.reporter_id = reporter_id
        self.language = language
        self.tracks = BoxTracker()
        self.counts: Counter[str] = Counter()
        self.sample_after = 0.0

    def process(self, frame: np.ndarray, timestamp: float) -> np.ndarray:
        self.counts["frames"] += 1
        masks = []
        if self.face:
            faces = self.face.detect(frame)
            self.counts["faces"] += len(faces)
            candidates = []
            if self.identity and self.registry:
                for box in faces:
                    try:
                        embedding = self.identity.embed_box(frame, box)
                        if self.registry.identify_embedding(
                            embedding, reporter_id=self.reporter_id
                        ):
                            candidates.append(box)
                    except (ValueError, cv2.error):
                        continue
            confirmed = candidates[0] if len(candidates) == 1 else None
            for box, current in self.tracks.update(faces):
                if current and box is confirmed:
                    self.counts["reporter_face_frames"] += 1
                else:
                    masks.append((box, 0.14))

        if self.plates and self.text:
            plates, text = self.plates.detect(frame), self.text.detect(frame)
            self.counts["plates"] += len(plates)
            self.counts["text"] += len(text)
            regions = (*plates, *text)
            masks.extend((box, 0.09) for box in regions)
            if regions and timestamp >= self.sample_after:
                self.sample_after = timestamp + 2
                self.counts["ocr_words"] += len(
                    self.text.recognize(frame, self.language, regions).split()
                )

        for box, margin in masks:
            padded = bounded_box(
                (box.x1, box.y1, box.x2, box.y2), frame.shape, box.confidence, margin
            )
            if padded:
                frame[padded.y1 : padded.y2, padded.x1 : padded.x2] = 0
        return frame
