"""Weryfikacja jakości modeli na rzeczywistym, dostarczonym benchmarku."""

import importlib
import os
from collections.abc import Callable

import pytest

KPIProvider = Callable[[], dict[str, float]]


@pytest.fixture(scope="module")
def measured_kpis() -> dict[str, float]:
    """Ładuje lokalny benchmark wskazany przez AI_BENCHMARK_PROVIDER."""
    provider_path = os.environ.get("AI_BENCHMARK_PROVIDER")
    if not provider_path:
        pytest.skip(
            "Brak lokalnego zbioru i adaptera benchmarkowego; nie deklarujemy KPI "
            "na podstawie samych wartości konfiguracyjnych."
        )
    try:
        module_name, function_name = provider_path.split(":", maxsplit=1)
        provider_module = importlib.import_module(module_name)
        provider = getattr(provider_module, function_name)
    except (ImportError, AttributeError, ValueError) as error:
        pytest.fail(f"Nie można załadować adaptera benchmarku: {error}")
    if not callable(provider):
        pytest.fail("AI_BENCHMARK_PROVIDER musi wskazywać funkcję.")

    metrics = provider()
    required_keys = {
        "face_recall",
        "plate_recall",
        "text_recall",
        "wer",
    }
    if not isinstance(metrics, dict) or not required_keys.issubset(metrics):
        pytest.fail(f"Adapter benchmarku musi zwracać klucze: {sorted(required_keys)}.")
    return metrics


@pytest.mark.parametrize(
    ("metric_name", "minimum"),
    [
        ("face_recall", 0.97),
        ("plate_recall", 0.95),
        ("text_recall", 0.95),
    ],
)
def test_detection_recall_meets_target(
    measured_kpis: dict[str, float],
    metric_name: str,
    minimum: float,
) -> None:
    """Sprawdza recall zmierzony na benchmarku, nie wartość ustawienia."""
    measured = measured_kpis[metric_name]
    assert 0.0 <= measured <= 1.0, f"{metric_name} ma być proporcją 0..1"
    assert measured >= minimum, f"{metric_name}={measured:.3f}, wymagane >= {minimum:.2f}"


def test_word_error_rate_meets_target(measured_kpis: dict[str, float]) -> None:
    """Sprawdza WER zmierzony na transkrypcjach referencyjnych."""
    measured = measured_kpis["wer"]
    assert measured >= 0.0, "WER nie może być ujemny"
    assert measured <= 0.90, f"WER={measured:.3f}, wymagane <= 0.90"
