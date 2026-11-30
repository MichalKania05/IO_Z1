"""OCR tekstu i tablic rejestracyjnych oraz maskowanie regionów."""

from dataclasses import dataclass
from io import BytesIO
from typing import Literal, Protocol

from app.config import settings
from app.crypto_retention.cipher import encrypt_fragment


class TextResourceUnavailable(RuntimeError):
    """Brakuje modelu OCR, danych języka lub biblioteki obrazu."""


class TextOCRError(ValueError):
    """Nie można odczytać ani przygotować regionu tekstowego."""


@dataclass(frozen=True)
class TextBox:
    """Współrzędne i tekst wykryty przez OCR."""

    x1: int
    y1: int
    x2: int
    y2: int
    text: str
    confidence: float
    kind: Literal["text", "license_plate"]

    def __post_init__(self) -> None:
        if (
            self.x2 <= self.x1
            or self.y2 <= self.y1
            or not 0.0 <= self.confidence <= 1.0
            or not self.text
        ):
            raise TextOCRError("Niepoprawny wynik detekcji tekstu.")


@dataclass(frozen=True)
class ReversibleTextRegion:
    """Zaszyfrowana kopia tekstu i jego położenie w kadrze."""

    frame_index: int
    box: TextBox
    ciphertext: str


@dataclass(frozen=True)
class TextFrameResult:
    """Przetworzony obraz i zaszyfrowane regiony tekstowe."""

    pseudonymized_jpeg: bytes
    regions: tuple[TextBox, ...]
    reversible_regions: tuple[ReversibleTextRegion, ...]


class TextOCRAdapter(Protocol):
    """Adapter OCR obsługujący polski i angielski oraz tablice."""

    def recognize(
        self,
        frame_jpeg: bytes,
        *,
        language: Literal["pl", "en"],
    ) -> tuple[TextBox, ...]:
        """Zwraca wszystkie obsłużone regiony tekstowe."""


class LicensePlateAdapter(Protocol):
    """Opcjonalny, lokalny detektor tablic rejestracyjnych."""

    def detect(
        self,
        frame_jpeg: bytes,
        *,
        language: Literal["pl", "en"],
    ) -> tuple[TextBox, ...]:
        """Zwraca wykryte tablice z rozpoznanym tekstem."""


class FrameTextProcessor:
    """Maskuje tekst i tablice, zachowując zaszyfrowany materiał odwracalny."""

    def __init__(
        self,
        ocr: TextOCRAdapter,
        plate_detector: LicensePlateAdapter | None = None,
        *,
        target_recall: float | None = None,
    ) -> None:
        recall = target_recall or settings.text_target_recall
        if not 0.0 < recall <= 1.0:
            raise ValueError("Nieprawidłowy docelowy recall OCR.")
        self._ocr = ocr
        self._plate_detector = plate_detector
        self.target_recall = recall

    @staticmethod
    def _crop_jpeg(frame_jpeg: bytes, box: TextBox) -> bytes:
        try:
            from PIL import Image
        except ImportError as error:
            raise TextResourceUnavailable(
                "Maskowanie tekstu wymaga biblioteki Pillow."
            ) from error

        try:
            with Image.open(BytesIO(frame_jpeg)) as image:
                crop = image.crop((box.x1, box.y1, box.x2, box.y2)).convert("RGB")
                buffer = BytesIO()
                crop.save(buffer, format="JPEG", quality=95)
                return buffer.getvalue()
        except Exception as error:
            raise TextOCRError("Nie można odczytać lub wyciąć regionu tekstowego.") from error

    @staticmethod
    def _mask_frame(frame_jpeg: bytes, boxes: tuple[TextBox, ...]) -> bytes:
        try:
            from PIL import Image
        except ImportError as error:
            raise TextResourceUnavailable(
                "Maskowanie tekstu wymaga biblioteki Pillow."
            ) from error

        try:
            with Image.open(BytesIO(frame_jpeg)) as image:
                result = image.convert("RGB")
                for box in boxes:
                    # Gęsty, trwały kolor zasłania tekst; nie usuwa zaszyfrowanego obrazu.
                    rectangle = tuple(
                        (box.x1, box.y1, box.x2, box.y2)
                    )
                    from PIL import ImageDraw
                    ImageDraw.Draw(result).rectangle(rectangle, fill=(0, 0, 0))
                buffer = BytesIO()
                result.save(buffer, format="JPEG", quality=92)
                return buffer.getvalue()
        except Exception as error:
            raise TextOCRError("Nie można zastosować maskowania regionu tekstu.") from error

    def process_frame(
        self,
        frame_jpeg: bytes,
        frame_index: int,
        *,
        media_id: str,
        language: Literal["pl", "en"],
    ) -> TextFrameResult:
        """Wykrywa i maskuje tekst, zachowując zaszyfrowane regiony."""
        if language not in {"pl", "en"}:
            raise ValueError("Obsługiwane są tylko języki PL i EN.")
        if frame_index < 0 or not frame_jpeg:
            raise TextOCRError("Niepoprawny indeks lub pusty bufor kadru.")
        if not media_id.strip():
            raise ValueError("Media ID nie może być pusty.")

        text_regions = self._ocr.recognize(frame_jpeg, language=language)
        plate_regions: tuple[TextBox, ...] = ()
        if self._plate_detector is not None:
            plate_regions = self._plate_detector.detect(
                frame_jpeg,
                language=language,
            )

        unique_regions: dict[tuple[int, int, int, int], TextBox] = {}
        for region in (*text_regions, *plate_regions):
            key = (region.x1, region.y1, region.x2, region.y2)
            existing = unique_regions.get(key)
            if existing is None or region.confidence > existing.confidence:
                unique_regions[key] = region

        regions = tuple(unique_regions.values())
        reversible_regions: list[ReversibleTextRegion] = []
        for region in regions:
            original_crop = self._crop_jpeg(frame_jpeg, region)
            payload = (
                region.text.encode("utf-8")
                + b"\0"
                + original_crop
            )
            associated_data = (
                f"text:{media_id}:{frame_index}:{region.kind}".encode("utf-8")
            )
            ciphertext = encrypt_fragment(payload, associated_data=associated_data)
            reversible_regions.append(
                ReversibleTextRegion(
                    frame_index=frame_index,
                    box=region,
                    ciphertext=ciphertext,
                )
            )

        pseudonymized = self._mask_frame(frame_jpeg, regions)
        return TextFrameResult(
            pseudonymized_jpeg=pseudonymized,
            regions=regions,
            reversible_regions=tuple(reversible_regions),
        )
