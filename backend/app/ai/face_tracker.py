"""Wykrywanie i śledzenie twarzy z pseudonimizacją osób trzecich."""

from dataclasses import dataclass
from io import BytesIO
from typing import Protocol

from app.config import settings
from app.crypto_retention.cipher import encrypt_fragment
from app.media.reporter_id import ReporterIdentityRegistry


class AIResourceUnavailable(RuntimeError):
    """Brakuje modelu, zasobu lub zależności wymaganej przez moduł AI."""


class FaceDetectionError(ValueError):
    """Nie można zinterpretować wyniku detektora twarzy."""


@dataclass(frozen=True)
class FaceBox:
    """Współrzędne twarzy w układzie pikseli obrazu."""

    x1: int
    y1: int
    x2: int
    y2: int
    confidence: float

    def __post_init__(self) -> None:
        if (
            self.x2 <= self.x1
            or self.y2 <= self.y1
            or not 0.0 <= self.confidence <= 1.0
        ):
            raise FaceDetectionError("Niepoprawne współrzędne lub pewność twarzy.")


@dataclass(frozen=True)
class FaceTrack:
    """Obiekt w trackerze powiązany ze stabilnym identyfikatorem śladu."""

    track_id: int
    box: FaceBox
    reporter_match: bool


@dataclass(frozen=True)
class ReversibleFaceRegion:
    """Zaszyfrowany oryginalny region i jego pozycja w kadrze."""

    track_id: int
    frame_index: int
    box: FaceBox
    ciphertext: str


@dataclass(frozen=True)
class FaceFrameResult:
    """Wynik przetworzenia jednego kadru."""

    pseudonymized_jpeg: bytes
    tracks: tuple[FaceTrack, ...]
    reversible_regions: tuple[ReversibleFaceRegion, ...]


class FaceDetector(Protocol):
    """Adapter lokalnego detektora twarzy."""

    def detect(self, frame_jpeg: bytes) -> tuple[FaceBox, ...]:
        """Zwraca wykryte pola twarzy; adapter musi zgłosić brak modelu."""


class FaceEmbedder(Protocol):
    """Adapter cech twarzy dla dopasowania do reportera."""

    def embed(self, frame_jpeg: bytes, box: FaceBox) -> tuple[float, ...]:
        """Zwraca wektor jednej twarzy lub zgłasza AIResourceUnavailable."""


class FaceTracker:
    """Śledzi twarze prostym trackerem IoU i przygotowuje pseudonimizację.

    Konfiguracja 97% jest celem walidacyjnym modelu. Moduł nie zgłasza,
    że osiągnięto próg bez wyników jakościowego benchmarku.
    """

    def __init__(
        self,
        detector: FaceDetector,
        embedder: FaceEmbedder,
        reporter_registry: ReporterIdentityRegistry,
        *,
        target_recall: float | None = None,
        iou_threshold: float = 0.3,
    ) -> None:
        recall = target_recall or settings.face_target_recall
        if not 0.0 < recall <= 1.0:
            raise ValueError("Nieprawidłowy docelowy recall detektora twarzy.")
        if not 0.0 < iou_threshold <= 1.0:
            raise ValueError("Nieprawidłowy próg IoU śledzenia.")
        self._detector = detector
        self._embedder = embedder
        self._reporter_registry = reporter_registry
        self.target_recall = recall
        self._iou_threshold = iou_threshold
        self._tracks: dict[int, FaceBox] = {}
        self._next_track_id = 1

    @staticmethod
    def _iou(left: FaceBox, right: FaceBox) -> float:
        intersection_width = max(
            0,
            min(left.x2, right.x2) - max(left.x1, right.x1),
        )
        intersection_height = max(
            0,
            min(left.y2, right.y2) - max(left.y1, right.y1),
        )
        intersection = intersection_width * intersection_height
        left_area = (left.x2 - left.x1) * (left.y2 - left.y1)
        right_area = (right.x2 - right.x1) * (right.y2 - right.y1)
        union = left_area + right_area - intersection
        return intersection / union if union > 0 else 0.0

    def _match_tracks(self, boxes: tuple[FaceBox, ...]) -> tuple[tuple[int, FaceBox], ...]:
        matched: set[int] = set()
        assigned: list[tuple[int, FaceBox]] = []
        for box in boxes:
            best_track_id: int | None = None
            best_iou = self._iou_threshold
            for track_id, previous_box in self._tracks.items():
                if track_id in matched:
                    continue
                score = self._iou(previous_box, box)
                if score > best_iou:
                    best_track_id = track_id
                    best_iou = score
            if best_track_id is None:
                best_track_id = self._next_track_id
                self._next_track_id += 1
            matched.add(best_track_id)
            assigned.append((best_track_id, box))
        self._tracks = {
            track_id: box
            for track_id, box in assigned
        }
        return tuple(assigned)

    @staticmethod
    def _crop_jpeg(frame_jpeg: bytes, box: FaceBox) -> bytes:
        try:
            from PIL import Image
        except ImportError as error:
            raise AIResourceUnavailable(
                "Moduł wymagający maskowania twarzy potrzebuje biblioteki Pillow."
            ) from error

        try:
            with Image.open(BytesIO(frame_jpeg)) as image:
                crop = image.crop((box.x1, box.y1, box.x2, box.y2)).convert("RGB")
                crop_buffer = BytesIO()
                crop.save(crop_buffer, format="JPEG", quality=90)
                return crop_buffer.getvalue()
        except Exception as error:
            raise FaceDetectionError("Nie można odczytać lub wyciąć kadru.") from error

    @staticmethod
    def _mask_frame(frame_jpeg: bytes, boxes: tuple[FaceBox, ...]) -> bytes:
        try:
            from PIL import Image, ImageFilter
        except ImportError as error:
            raise AIResourceUnavailable(
                "Moduł wymagający maskowania twarzy potrzebuje biblioteki Pillow."
            ) from error

        try:
            with Image.open(BytesIO(frame_jpeg)) as image:
                result = image.convert("RGB")
                for box in boxes:
                    crop = result.crop((box.x1, box.y1, box.x2, box.y2))
                    result.paste(crop.filter(ImageFilter.GaussianBlur(radius=18)), (
                        box.x1,
                        box.y1,
                        box.x2,
                        box.y2,
                    ))
                buffer = BytesIO()
                result.save(buffer, format="JPEG", quality=90)
                return buffer.getvalue()
        except Exception as error:
            raise FaceDetectionError("Nie można zaszyć maskowania w kadrze.") from error

    def process_frame(
        self,
        frame_jpeg: bytes,
        frame_index: int,
        *,
        media_id: str,
    ) -> FaceFrameResult:
        """Maskuje osoby trzecie i tworzy zaszyfrowany zapis każdego regionu."""
        if frame_index < 0 or not frame_jpeg:
            raise FaceDetectionError("Niepoprawny indeks lub pusty bufor kadru.")
        if not media_id.strip():
            raise ValueError("Media ID nie może być pusty.")

        boxes = self._detector.detect(frame_jpeg)
        assigned = self._match_tracks(boxes)
        third_party_boxes: list[FaceBox] = []
        tracks: list[FaceTrack] = []
        regions: list[ReversibleFaceRegion] = []

        for track_id, box in assigned:
            try:
                embedding = self._embedder.embed(frame_jpeg, box)
                reporter_match = (
                    self._reporter_registry.identify_embedding(embedding) is not None
                )
            except (AIResourceUnavailable, ValueError):
                # Nieznana osoba jest traktowana jako osoba trzecia: polityka fail-closed.
                reporter_match = False

            tracks.append(FaceTrack(track_id, box, reporter_match))
            if reporter_match:
                continue

            third_party_boxes.append(box)
            original_crop = self._crop_jpeg(frame_jpeg, box)
            associated_data = (
                f"face:{media_id}:{frame_index}:{track_id}".encode("utf-8")
            )
            ciphertext = encrypt_fragment(
                original_crop,
                associated_data=associated_data,
            )
            regions.append(
                ReversibleFaceRegion(
                    track_id=track_id,
                    frame_index=frame_index,
                    box=box,
                    ciphertext=ciphertext,
                )
            )

        pseudonymized = self._mask_frame(
            frame_jpeg,
            tuple(third_party_boxes),
        )
        return FaceFrameResult(
            pseudonymized_jpeg=pseudonymized,
            tracks=tuple(tracks),
            reversible_regions=tuple(regions),
        )
