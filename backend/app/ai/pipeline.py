"""Główny potok odwracalnej pseudonimizacji warstw obrazu i głosu."""

from dataclasses import dataclass
from typing import Literal

from app.ai.face_tracker import FaceFrameResult, FaceTracker
from app.ai.text_ocr import FrameTextProcessor, TextFrameResult
from app.ai.voice_mod import VoiceModificationResult, VoiceProcessor
from app.auth.security import AuthenticatedPrincipal
from app.crypto_retention.cipher import decrypt_fragment
from app.models import PseudonymizationCategory


class PseudonymizationPipelineError(RuntimeError):
    """Potok nie może bezpiecznie zakończyć przetwarzania."""


@dataclass(frozen=True)
class ProcessingConfig:
    """Włączone rodzaje pseudonimizacji i język materiału."""

    enabled_categories: frozenset[PseudonymizationCategory]
    language: Literal["pl", "en"] = "pl"
    removed_voice_terms: tuple[str, ...] = ()
    reporter_id: str | None = None


@dataclass(frozen=True)
class ReversibleFrameManifest:
    """Wskaźniki do zaszyfrowanych regionów jednego przetworzonego kadru."""

    media_id: str
    frame_index: int
    face_ciphertexts: tuple[str, ...]
    text_ciphertexts: tuple[str, ...]


@dataclass(frozen=True)
class FrameProcessingResult:
    """Wynik potoku dla pojedynczego obrazu."""

    pseudonymized_jpeg: bytes
    reversible_manifest: ReversibleFrameManifest


@dataclass(frozen=True)
class VoiceProcessingManifest:
    """Wskaźniki do zaszyfrowanych fragmentów audio."""

    media_id: str
    voice_track_id: str
    voice_ciphertexts: tuple[str, ...]
    reporter_excluded: bool


@dataclass(frozen=True)
class AudioProcessingResult:
    """Wynik potoku dla jednej ścieżki dźwiękowej."""

    pseudonymized_audio: bytes
    reversible_manifest: VoiceProcessingManifest


class PseudonymizationPipeline:
    """Łączy wybrane moduły AI z AES-GCM i identyfikacją reportera."""

    def __init__(
        self,
        *,
        config: ProcessingConfig,
        face_tracker: FaceTracker | None = None,
        text_processor: FrameTextProcessor | None = None,
        voice_processor: VoiceProcessor | None = None,
    ) -> None:
        if not config.enabled_categories:
            raise PseudonymizationPipelineError(
                "Potok musi mieć co najmniej jeden włączony rodzaj pseudonimizacji."
            )
        self._config = config
        self._face_tracker = face_tracker
        self._text_processor = text_processor
        self._voice_processor = voice_processor

    def process_frame(
        self,
        frame_jpeg: bytes,
        frame_index: int,
        *,
        media_id: str,
    ) -> FrameProcessingResult:
        """Sekwencyjnie przetwarza włączone warstwy obrazu i tekstu."""
        if not frame_jpeg:
            raise PseudonymizationPipelineError("Pusty bufor obrazu.")
        if not media_id.strip():
            raise PseudonymizationPipelineError("Media ID nie może być pusty.")

        current_jpeg = frame_jpeg
        face_result: FaceFrameResult | None = None
        text_result: TextFrameResult | None = None

        if PseudonymizationCategory.FACE in self._config.enabled_categories:
            if self._face_tracker is None:
                raise PseudonymizationPipelineError(
                    "Moduł twarzy nie został skonfigurowany."
                )
            face_result = self._face_tracker.process_frame(
                current_jpeg,
                frame_index,
                media_id=media_id,
            )
            current_jpeg = face_result.pseudonymized_jpeg

        if PseudonymizationCategory.TXT in self._config.enabled_categories:
            if self._text_processor is None:
                raise PseudonymizationPipelineError(
                    "Moduł OCR nie został skonfigurowany."
                )
            text_result = self._text_processor.process_frame(
                current_jpeg,
                frame_index,
                media_id=media_id,
                language=self._config.language,
            )
            current_jpeg = text_result.pseudonymized_jpeg

        face_ciphertexts = (
            tuple(region.ciphertext for region in face_result.reversible_regions)
            if face_result is not None
            else ()
        )
        text_ciphertexts = (
            tuple(region.ciphertext for region in text_result.reversible_regions)
            if text_result is not None
            else ()
        )
        manifest = ReversibleFrameManifest(
            media_id=media_id,
            frame_index=frame_index,
            face_ciphertexts=face_ciphertexts,
            text_ciphertexts=text_ciphertexts,
        )
        return FrameProcessingResult(
            pseudonymized_jpeg=current_jpeg,
            reversible_manifest=manifest,
        )

    def process_audio(
        self,
        audio: bytes,
        *,
        media_id: str,
        voice_track_id: str,
    ) -> AudioProcessingResult:
        """Przetwarza głos tylko, gdy kategoria VOICE jest włączona."""
        if not media_id.strip() or not voice_track_id.strip():
            raise PseudonymizationPipelineError(
                "Media ID i identyfikator ścieżki są wymagane."
            )
        if PseudonymizationCategory.VOICE not in self._config.enabled_categories:
            return AudioProcessingResult(
                pseudonymized_audio=audio,
                reversible_manifest=VoiceProcessingManifest(
                    media_id=media_id,
                    voice_track_id=voice_track_id,
                    voice_ciphertexts=(),
                    reporter_excluded=False,
                ),
            )
        if self._voice_processor is None:
            raise PseudonymizationPipelineError(
                "Moduł głosu nie został skonfigurowany."
            )

        result: VoiceModificationResult = self._voice_processor.process(
            audio,
            media_id=media_id,
            language=self._config.language,
            removed_terms=self._config.removed_voice_terms,
        )
        voice_ciphertexts = tuple(
            region.ciphertext
            for region in result.reversible_regions
        )
        return AudioProcessingResult(
            pseudonymized_audio=result.audio,
            reversible_manifest=VoiceProcessingManifest(
                media_id=media_id,
                voice_track_id=voice_track_id,
                voice_ciphertexts=voice_ciphertexts,
                reporter_excluded=result.reporter_excluded,
            ),
        )

    @staticmethod
    def restore_face_region(
        ciphertext: str,
        *,
        media_id: str,
        frame_index: int,
        track_id: int,
        principal: AuthenticatedPrincipal,
    ) -> bytes:
        """Odtwarza zaszyfrowany fragment twarzy dla uprawnionej sesji."""
        associated_data = (
            f"face:{media_id}:{frame_index}:{track_id}".encode("utf-8")
        )
        return decrypt_fragment(
            ciphertext,
            associated_data=associated_data,
            principal=principal,
        )

    @staticmethod
    def restore_text_region(
        ciphertext: str,
        *,
        media_id: str,
        frame_index: int,
        kind: Literal["text", "license_plate"],
        principal: AuthenticatedPrincipal,
    ) -> bytes:
        """Odtwarza zaszyfrowany region tekstu dla uprawnionej sesji."""
        associated_data = (
            f"text:{media_id}:{frame_index}:{kind}".encode("utf-8")
        )
        return decrypt_fragment(
            ciphertext,
            associated_data=associated_data,
            principal=principal,
        )

    @staticmethod
    def restore_voice_region(
        ciphertext: str,
        *,
        media_id: str,
        voice_track_id: str,
        principal: AuthenticatedPrincipal,
    ) -> bytes:
        """Odtwarza zaszyfrowany oryginał ścieżki głosowej dla uprawnionej sesji."""
        associated_data = (
            f"voice:{media_id}:{voice_track_id}".encode("utf-8")
        )
        return decrypt_fragment(
            ciphertext,
            associated_data=associated_data,
            principal=principal,
        )
