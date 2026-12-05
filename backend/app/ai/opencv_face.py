"""Lokalny detektor twarzy oparty o kaskadę Haar z OpenCV."""

from collections.abc import Sequence

from app.ai.face_tracker import (
    AIResourceUnavailable,
    FaceBox,
    FaceDetectionError,
    FaceTracker,
)
from app.media.reporter_id import ReporterIdentityRegistry


class OpenCVHaarFaceDetector:
    """Wykrywa twarze frontalne i profilowe; nie wymaga pobierania modelu z sieci."""

    def __init__(self) -> None:
        try:
            import cv2
        except ImportError as error:
            raise AIResourceUnavailable(
                "Wykrywanie twarzy wymaga pakietu opencv-python-headless."
            ) from error

        self._cv2 = cv2
        cascade_dir = cv2.data.haarcascades
        cascade_names = (
            "haarcascade_frontalface_default.xml",
            "haarcascade_profileface.xml",
        )
        self._classifiers = tuple(
            cv2.CascadeClassifier(cascade_dir + cascade_name)
            for cascade_name in cascade_names
        )
        if not self._classifiers or any(
            classifier.empty() for classifier in self._classifiers
        ):
            raise AIResourceUnavailable(
                "Nie znaleziono wbudowanego modelu twarzy OpenCV."
            )

    def detect(self, frame_jpeg: bytes) -> tuple[FaceBox, ...]:
        import numpy as np

        image = self._cv2.imdecode(
            np.frombuffer(frame_jpeg, dtype=np.uint8),
            self._cv2.IMREAD_GRAYSCALE,
        )
        if image is None:
            raise FaceDetectionError("Nie można odczytać obrazu wejściowego.")

        image = self._cv2.equalizeHist(image)
        min_dimension = max(20, min(image.shape[:2]) // 40)
        detections: list[FaceBox] = []
        for classifier in self._classifiers:
            matches = classifier.detectMultiScale(
                image,
                scaleFactor=1.05,
                minNeighbors=3,
                minSize=(min_dimension, min_dimension),
            )
            for x, y, width, height in matches:
                detections.append(
                    FaceBox(
                        x1=max(0, int(x)),
                        y1=max(0, int(y)),
                        x2=min(image.shape[1], int(x + width)),
                        y2=min(image.shape[0], int(y + height)),
                        confidence=1.0,
                    )
                )

        unique: list[FaceBox] = []
        for candidate in detections:
            if any(self._overlap(candidate, existing) >= 0.5 for existing in unique):
                continue
            unique.append(candidate)
        return tuple(unique)

    @staticmethod
    def _overlap(left: FaceBox, right: FaceBox) -> float:
        intersection_width = max(
            0,
            min(left.x2, right.x2) - max(left.x1, right.x1),
        )
        intersection_height = max(
            0,
            min(left.y2, right.y2) - max(left.y1, right.y1),
        )
        intersection = intersection_width * intersection_height
        union = (
            (left.x2 - left.x1) * (left.y2 - left.y1)
            + (right.x2 - right.x1) * (right.y2 - right.y1)
            - intersection
        )
        return intersection / union if union > 0 else 0.0


class _NoFaceEmbeddingExtractor:
    """Pusty rejestr dopasowań oznacza maskowanie wszystkich wykrytych twarzy."""

    def extract_face_embeddings(
        self,
        image_bytes: bytes,
    ) -> Sequence[Sequence[float]]:
        _ = image_bytes
        return ()


class _UnknownFaceEmbedder:
    def embed(
        self,
        frame_jpeg: bytes,
        box: FaceBox,
    ) -> tuple[float, ...]:
        _ = frame_jpeg, box
        return (0.0,)


def create_face_tracker() -> FaceTracker:
    """Tworzy tracker fail-closed bez wyjątków dla rozpoznanego reportera."""
    registry = ReporterIdentityRegistry(
        _NoFaceEmbeddingExtractor(),
        similarity_threshold=1.0,
    )
    return FaceTracker(
        detector=OpenCVHaarFaceDetector(),
        embedder=_UnknownFaceEmbedder(),
        reporter_registry=registry,
    )
