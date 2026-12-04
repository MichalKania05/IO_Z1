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
    """Wykrywa frontalne twarze; nie wymaga pobierania modelu z sieci."""

    def __init__(self) -> None:
        try:
            import cv2
        except ImportError as error:
            raise AIResourceUnavailable(
                "Wykrywanie twarzy wymaga pakietu opencv-python-headless."
            ) from error

        cascade_path = (
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        self._cv2 = cv2
        self._classifier = cv2.CascadeClassifier(cascade_path)
        if self._classifier.empty():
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

        detections = self._classifier.detectMultiScale(
            image,
            scaleFactor=1.1,
            minNeighbors=5,
            minSize=(30, 30),
        )
        return tuple(
            FaceBox(
                x1=int(x),
                y1=int(y),
                x2=int(x + width),
                y2=int(y + height),
                confidence=1.0,
            )
            for x, y, width, height in detections
        )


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
