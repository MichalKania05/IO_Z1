"""Rejestry implementacji AI i przetwarzania mediów konfigurowane przez aplikację."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.ai.pipeline import ProcessingConfig
from app.media.reporter_id import ReporterIdentityRegistry
from app.models import PseudonymizationCategory


@dataclass(frozen=True)
class MediaProcessingOutcome:
    """Plik wyjściowy i metryki zwrócone przez implementację potoku."""

    output_path: Path
    bytes_processed: int
    removed_words: int
    processing_seconds: float
    reversible_manifest: list[dict[str, str]]


class MediaProcessor(Protocol):
    """Interfejs integracji konkretnego transkodera i adapterów AI."""

    def process_file(
        self,
        source_path: Path,
        *,
        media_id: str,
        config: ProcessingConfig,
    ) -> MediaProcessingOutcome:
        """Pseudonimizuje plik i zapisuje wynik w katalogu magazynu mediów."""

    def process_rtsp(
        self,
        source_url: str,
        *,
        config: ProcessingConfig,
        max_duration_seconds: int,
    ) -> MediaProcessingOutcome:
        """Przetwarza do 30 minut zweryfikowanego strumienia RTSP."""


class ConsentVerifier(Protocol):
    """Weryfikuje zapis zgody w zaufanym, niezależnym źródle."""

    def verify_reporter_consent(
        self,
        consent_record_id: str,
        *,
        reporter_id: str,
        requested_by: str,
    ) -> bool:
        """Potwierdza zakres i aktualność zgody na wzorzec twarzy reportera."""


_media_processor: MediaProcessor | None = None
_reporter_registry: ReporterIdentityRegistry | None = None
_consent_verifier: ConsentVerifier | None = None


def configure_media_processor(processor: MediaProcessor) -> None:
    """Rejestruje implementację potoku dostarczoną przez wdrożenie."""
    global _media_processor
    _media_processor = processor


def get_media_processor() -> MediaProcessor | None:
    """Zwraca aktualnie skonfigurowany procesor lub None."""
    return _media_processor


def configure_reporter_registry(registry: ReporterIdentityRegistry) -> None:
    """Rejestruje magazyn wzorców reportera dla bieżącego procesu."""
    global _reporter_registry
    _reporter_registry = registry


def get_reporter_registry() -> ReporterIdentityRegistry | None:
    """Zwraca rejestr reportera skonfigurowany przez wdrożenie."""
    return _reporter_registry


def configure_consent_verifier(verifier: ConsentVerifier) -> None:
    """Rejestruje weryfikator zgód używany przy danych biometrycznych."""
    global _consent_verifier
    _consent_verifier = verifier


def get_consent_verifier() -> ConsentVerifier | None:
    """Zwraca zaufany weryfikator zgód lub None."""
    return _consent_verifier


ALL_ADMIN_SCOPES = frozenset(
    {
        "users:write",
        "config:write",
        "media:write",
        "media:read:any",
        "media:decrypt",
        "reporter:write",
        "stats:read:any",
        "stats:read:own",
        "audit:read",
    }
)

DEFAULT_USER_SCOPES = frozenset(
    {
        "media:write",
        "media:decrypt",
        "reporter:write",
        "stats:read:own",
    }
)

ALLOWED_SCOPES = ALL_ADMIN_SCOPES | DEFAULT_USER_SCOPES
ALLOWED_CATEGORIES = frozenset(PseudonymizationCategory)
