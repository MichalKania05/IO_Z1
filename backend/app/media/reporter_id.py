"""Dopasowywanie reportera do jawnie zarejestrowanych wzorców twarzy."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from threading import RLock
import json
from pathlib import Path


class ReporterIdentityError(ValueError):
    """Nie można bezpiecznie zarejestrować lub dopasować tożsamości reportera."""


class FaceEmbeddingExtractor(Protocol):
    """Interfejs dla zatwierdzonego lokalnego ekstraktora cech twarzy."""

    def extract_face_embeddings(
        self,
        image_bytes: bytes,
    ) -> Sequence[Sequence[float]]:
        """Zwraca osobny wektor cech dla każdej wykrytej twarzy."""


@dataclass(frozen=True)
class ReporterMatch:
    """Pewne dopasowanie twarzy do zarejestrowanego reportera."""

    reporter_id: str
    similarity: float
    consent_record_id: str


class ReporterIdentityRegistry:
    """Rejestruje wzorce w pamięci i zwraca tylko jednoznaczne dopasowania.

    Surowe zdjęcia nie są przechowywane. Przy braku pewnego dopasowania metoda
    zwraca None, aby system nadrzędny pozostawił maskowanie włączone.
    """

    def __init__(
        self,
        extractor: FaceEmbeddingExtractor,
        *,
        similarity_threshold: float,
        ambiguity_margin: float = 0.05,
    ) -> None:
        if (
            not math.isfinite(similarity_threshold)
            or not 0 < similarity_threshold <= 1
            or not math.isfinite(ambiguity_margin)
            or not 0 <= ambiguity_margin <= 2
        ):
            raise ValueError("Nieprawidłowy próg dopasowania reportera.")

        self._extractor = extractor
        self._similarity_threshold = similarity_threshold
        self._ambiguity_margin = ambiguity_margin
        self._embedding_size: int | None = None
        self._lock = RLock()
        self._voice_samples: dict[str, tuple[float, ...]] = {}
        self._references: dict[str, list[tuple[tuple[float, ...], str]]] = {}
        self._verified_voice_tracks: dict[str, dict[str, str]] = {}

    @staticmethod
    def _normalize_embedding(values: Sequence[float]) -> tuple[float, ...]:
        try:
            vector = tuple(float(value) for value in values)
        except (TypeError, ValueError, OverflowError) as error:
            raise ReporterIdentityError("Wektor twarzy ma niepoprawny format.") from error

        if not vector or any(not math.isfinite(value) for value in vector):
            raise ReporterIdentityError("Wektor twarzy jest pusty lub nieprawidłowy.")
        magnitude = math.hypot(*vector)
        if magnitude == 0 or not math.isfinite(magnitude):
            raise ReporterIdentityError("Wektor twarzy nie może mieć zerowej normy.")
        return tuple(value / magnitude for value in vector)

    def _extract_single_face(self, image_bytes: bytes) -> tuple[float, ...]:
        if not image_bytes:
            raise ReporterIdentityError("Zdjęcie nie może być puste.")
        embeddings = self._extractor.extract_face_embeddings(image_bytes)
        if len(embeddings) != 1:
            raise ReporterIdentityError(
                "Zdjęcie wzorcowe lub wejściowe musi zawierać dokładnie jedną twarz."
            )
        return self._normalize_embedding(embeddings[0])

    def register_reference_photo(
        self,
        reporter_id: str,
        image_bytes: bytes,
        *,
        consent_record_id: str,
        consent_verified: bool,
    ) -> None:
        """Dodaje wzorzec po potwierdzeniu zgody i zachowuje wyłącznie wektor."""
        if not reporter_id.strip():
            raise ReporterIdentityError("Identyfikator reportera nie może być pusty.")
        if not consent_verified or not consent_record_id.strip():
            raise ReporterIdentityError(
                "Rejestracja wzorca wymaga potwierdzonej i udokumentowanej zgody."
            )

        embedding = self._extract_single_face(image_bytes)
        with self._lock:
            if self._embedding_size is not None and len(embedding) != self._embedding_size:
                raise ReporterIdentityError("Wektor ma inną długość niż pozostałe wzorce.")
            references = self._references.setdefault(reporter_id, [])
            if len(references) >= 10:
                raise ReporterIdentityError("Można dodać do 10 zdjęć.")
            self._embedding_size = len(embedding)
            references.append((embedding, consent_record_id))

    def reference_records(self, reporter_id: str) -> frozenset[str]:
        with self._lock:
            return frozenset(record for _, record in self._references.get(reporter_id, ()))

    def register_voice_embedding(self, reporter_id: str, embedding: Sequence[float]) -> None:
        vector = self._normalize_embedding(embedding)
        with self._lock:
            if reporter_id not in self._references:
                raise ReporterIdentityError("Najpierw dodaj zdjęcie reportera.")
            self._voice_samples[reporter_id] = vector

    def voice_references(self, reporter_id: str) -> tuple[tuple[float, ...], ...]:
        with self._lock:
            vector = self._voice_samples.get(reporter_id)
            return (vector,) if vector is not None else ()

    def register_verified_voice_track(
        self,
        reporter_id: str,
        voice_track_id: str,
        *,
        consent_record_id: str,
        consent_verified: bool,
    ) -> None:
        """Łączy ścieżkę głosu z reporterem wyłącznie po osobnej weryfikacji."""
        if reporter_id not in self._references:
            raise ReporterIdentityError("Reporter nie ma zarejestrowanego wzorca twarzy.")
        if not voice_track_id.strip():
            raise ReporterIdentityError("Identyfikator ścieżki głosu nie może być pusty.")
        if not consent_verified or not consent_record_id.strip():
            raise ReporterIdentityError(
                "Przypisanie głosu wymaga osobnego potwierdzenia zgody."
            )
        self._verified_voice_tracks.setdefault(reporter_id, {})[
            voice_track_id
        ] = consent_record_id

    def is_verified_reporter_voice_track(
        self,
        reporter_id: str,
        voice_track_id: str,
    ) -> bool:
        """Sprawdza jawnie zatwierdzone przypisanie, nie wywodzi głosu z twarzy."""
        return voice_track_id in self._verified_voice_tracks.get(reporter_id, {})

    def identify_face(self, image_bytes: bytes) -> tuple[ReporterMatch | None, ...]:
        """Dopasowuje wykryte twarze; wynik None oznacza brak podstaw do wyłączenia."""
        if not image_bytes:
            raise ReporterIdentityError("Zdjęcie nie może być puste.")
        embeddings = self._extractor.extract_face_embeddings(image_bytes)
        return tuple(self.identify_embedding(embedding) for embedding in embeddings)

    def identify_embedding(
        self,
        embedding: Sequence[float],
        *,
        reporter_id: str | None = None,
    ) -> ReporterMatch | None:
        """Porównuje wektor z rejestrem i odrzuca wynik niepewny lub niejednoznaczny."""
        with self._lock:
            snapshot = {
                key: tuple(refs) for key, refs in self._references.items()
                if reporter_id is None or key == reporter_id
            }
            embedding_size = self._embedding_size
        if not snapshot:
            return None
        normalized = self._normalize_embedding(embedding)
        if len(normalized) != embedding_size:
            raise ReporterIdentityError("Wektor ma niezgodną długość.")

        reporter_scores: list[tuple[str, float, str]] = []
        for reporter_id, references in snapshot.items():
            best_reference = max(
                references,
                key=lambda reference: math.fsum(
                    left * right
                    for left, right in zip(normalized, reference[0], strict=True)
                ),
            )
            best_embedding, consent_record_id = best_reference
            similarity = math.fsum(
                left * right
                for left, right in zip(normalized, best_embedding, strict=True)
            )
            reporter_scores.append((reporter_id, similarity, consent_record_id))

        reporter_scores.sort(key=lambda result: result[1], reverse=True)
        best = reporter_scores[0]
        if best[1] < self._similarity_threshold:
            return None
        if (
            len(reporter_scores) > 1
            and best[1] - reporter_scores[1][1] < self._ambiguity_margin
        ):
            return None
        return ReporterMatch(
            reporter_id=best[0],
            similarity=best[1],
            consent_record_id=best[2],
        )

    def remove_reporter(self, reporter_id: str) -> bool:
        """Usuwa wzorce reportera z pamięci procesu."""
        with self._lock:
            removed = self._references.pop(reporter_id, None) is not None
            self._verified_voice_tracks.pop(reporter_id, None)
            self._voice_samples.pop(reporter_id, None)
            if not self._references:
                self._embedding_size = None
            return removed


class FileConsentVerifier:
    """Lokalny rejestr weryfikowanych zgód dostępny administratorowi systemu."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def verify_reporter_consent(self, consent_record_id: str, *, reporter_id: str, requested_by: str) -> bool:
        try:
            records = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(records, list) and any(
            isinstance(record, dict)
            and record.get("record_id") == consent_record_id
            and record.get("reporter_id") == reporter_id
            and record.get("operator_id") == requested_by
            for record in records
        )
