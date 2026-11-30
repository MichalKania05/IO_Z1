"""Rozpoznawanie mowy i modyfikacja głosu osób trzecich."""

from dataclasses import dataclass
from typing import Literal, Protocol

from app.config import settings
from app.crypto_retention.cipher import encrypt_fragment
from app.media.reporter_id import ReporterIdentityRegistry


class VoiceResourceUnavailable(RuntimeError):
    """Brakuje modelu ASR, adaptera przetwarzania głosu lub zasobu języka."""


class VoiceProcessingError(ValueError):
    """Wynik rozpoznawania lub przetwarzania głosu jest nieprawidłowy."""


@dataclass(frozen=True)
class VoiceRecognitionResult:
    """Transkrypcja fragmentu audio."""

    language: Literal["pl", "en"]
    text: str
    wer: float | None

    def __post_init__(self) -> None:
        if self.wer is not None and not 0.0 <= self.wer:
            raise VoiceProcessingError("WER nie może być ujemny.")


@dataclass(frozen=True)
class ReversibleVoiceRegion:
    """Zaszyfrowany oryginalny fragment audio."""

    segment_id: str
    start_seconds: float
    end_seconds: float
    ciphertext: str


@dataclass(frozen=True)
class VoiceModificationResult:
    """Wynik przetworzenia ścieżki głosowej."""

    audio: bytes
    recognition: VoiceRecognitionResult | None
    removed_word_count: int
    reversible_regions: tuple[ReversibleVoiceRegion, ...]
    reporter_excluded: bool


class SpeechRecognizer(Protocol):
    """Adapter rozpoznawania mowy PL/EN."""

    def recognize(
        self,
        audio: bytes,
        *,
        language: Literal["pl", "en"],
    ) -> VoiceRecognitionResult:
        """Zwraca transkrypcję i opcjonalnie zmierzone WER."""


class VoiceModifierAdapter(Protocol):
    """Adapter lokalnej modyfikacji parametrów ścieżki głosowej."""

    def modify_third_party(
        self,
        original_audio: bytes,
    ) -> bytes:
        """Zwraca zmodyfikowaną wersję głosu osoby trzeciej."""


class VoiceProcessor:
    """Rozpoznaje mowę i usuwa słowa głosu osób trzecich."""

    def __init__(
        self,
        recognizer: SpeechRecognizer,
        modifier: VoiceModifierAdapter,
        reporter_registry: ReporterIdentityRegistry,
        *,
        voice_track_id: str,
        reporter_id: str,
        max_wer: float | None = None,
    ) -> None:
        wer_limit = max_wer or settings.voice_max_wer
        if not 0.0 <= wer_limit <= 1.0:
            raise ValueError("Nieprawidłowy limit WER.")
        if not voice_track_id.strip() or not reporter_id.strip():
            raise VoiceProcessingError("Identyfikatory ścieżki i reportera są wymagane.")
        self._recognizer = recognizer
        self._modifier = modifier
        self._reporter_registry = reporter_registry
        self._voice_track_id = voice_track_id
        self._reporter_id = reporter_id
        self.max_wer = wer_limit

    def process(
        self,
        audio: bytes,
        *,
        media_id: str,
        language: Literal["pl", "en"],
        removed_terms: tuple[str, ...] = (),
    ) -> VoiceModificationResult:
        """Modyfikuje głos, chyba że ścieżka jest jawnie przypisana reporterowi."""
        if language not in {"pl", "en"}:
            raise ValueError("Obsługiwane są tylko języki PL i EN.")
        if not media_id.strip() or not audio:
            raise VoiceProcessingError("Media ID i bufor audio są wymagane.")

        recognition = self._recognizer.recognize(audio, language=language)
        if recognition.wer is not None and recognition.wer > self.max_wer:
            raise VoiceProcessingError(
                "Rozpoznawanie nie spełnia skonfigurowanego limitu WER."
            )

        is_reporter = self._reporter_registry.is_verified_reporter_voice_track(
            self._reporter_id,
            self._voice_track_id,
        )
        if is_reporter:
            reversible_regions: tuple[ReversibleVoiceRegion, ...] = ()
            return VoiceModificationResult(
                audio=audio,
                recognition=recognition,
                removed_word_count=0,
                reversible_regions=reversible_regions,
                reporter_excluded=True,
            )

        normalized_terms = {
            term.strip().casefold()
            for term in removed_terms
            if term.strip()
        }
        removed_word_count = sum(
            1
            for word in recognition.text.split()
            if word.strip(".,!?;:\"'()").casefold() in normalized_terms
        )

        modified_audio = self._modifier.modify_third_party(audio)
        associated_data = (
            f"voice:{media_id}:{self._voice_track_id}".encode("utf-8")
        )
        ciphertext = encrypt_fragment(audio, associated_data=associated_data)
        region = ReversibleVoiceRegion(
            segment_id=f"{media_id}:{self._voice_track_id}",
            start_seconds=0.0,
            end_seconds=0.0,
            ciphertext=ciphertext,
        )
        return VoiceModificationResult(
            audio=modified_audio,
            recognition=recognition,
            removed_word_count=removed_word_count,
            reversible_regions=(region,),
            reporter_excluded=False,
        )
