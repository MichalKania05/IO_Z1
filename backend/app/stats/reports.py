"""Obliczanie raportów per plik i globalnych metryk przetwarzania."""

import csv
import io
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ProcessingMetric


@dataclass(frozen=True)
class ProcessingReport:
    """Podsumowanie wydajności i skali przetwarzania."""

    media_file_id: str | None
    processing_runs: int
    removed_words: int
    processing_seconds: float
    bytes_processed: int
    throughput_bytes_per_second: float
    last_processed_at: datetime | None

    def to_dict(self) -> dict[str, int | float | str | None]:
        """Zwraca przenośną reprezentację JSON."""
        result = asdict(self)
        if self.last_processed_at is not None:
            result["last_processed_at"] = self.last_processed_at.isoformat()
        return result


def _report_from_row(
    row: tuple[int, int, float, int, datetime | None],
    media_file_id: str | None,
) -> ProcessingReport:
    runs, words, seconds, bytes_processed, last_processed_at = row
    safe_seconds = max(float(seconds or 0.0), 0.0)
    safe_bytes = max(int(bytes_processed or 0), 0)
    throughput = safe_bytes / safe_seconds if safe_seconds > 0 else 0.0
    return ProcessingReport(
        media_file_id=media_file_id,
        processing_runs=int(runs or 0),
        removed_words=int(words or 0),
        processing_seconds=safe_seconds,
        bytes_processed=safe_bytes,
        throughput_bytes_per_second=throughput,
        last_processed_at=last_processed_at,
    )


def get_media_report(
    session: Session,
    media_file_id: UUID,
    *,
    owner_id: UUID | None = None,
) -> ProcessingReport:
    """Zestawia metryki zapisane dla jednego wyniku."""
    statement = select(
        func.count(ProcessingMetric.id),
        func.coalesce(func.sum(ProcessingMetric.removed_words), 0),
        func.coalesce(func.sum(ProcessingMetric.processing_seconds), 0.0),
        func.coalesce(func.sum(ProcessingMetric.bytes_processed), 0),
        func.max(ProcessingMetric.created_at),
    ).where(ProcessingMetric.media_file_id == media_file_id)
    if owner_id is not None:
        statement = statement.where(ProcessingMetric.owner_id == owner_id)
    row = session.execute(statement).one()
    return _report_from_row(row, str(media_file_id))


def get_global_report(
    session: Session,
    *,
    owner_id: UUID | None = None,
) -> ProcessingReport:
    """Agreguje statystyki dla wszystkich przebiegów lub jednego właściciela."""
    statement = select(
        func.count(ProcessingMetric.id),
        func.coalesce(func.sum(ProcessingMetric.removed_words), 0),
        func.coalesce(func.sum(ProcessingMetric.processing_seconds), 0.0),
        func.coalesce(func.sum(ProcessingMetric.bytes_processed), 0),
        func.max(ProcessingMetric.created_at),
    )
    if owner_id is not None:
        statement = statement.where(ProcessingMetric.owner_id == owner_id)
    row = session.execute(statement).one()
    return _report_from_row(row, None)


def get_all_reports(session: Session) -> list[ProcessingReport]:
    """Zwraca raporty per plik w jednym agregującym zapytaniu."""
    statement = (
        select(
            ProcessingMetric.media_file_id,
            func.count(ProcessingMetric.id),
            func.coalesce(func.sum(ProcessingMetric.removed_words), 0),
            func.coalesce(func.sum(ProcessingMetric.processing_seconds), 0.0),
            func.coalesce(func.sum(ProcessingMetric.bytes_processed), 0),
            func.max(ProcessingMetric.created_at),
        )
        .group_by(ProcessingMetric.media_file_id)
        .order_by(ProcessingMetric.media_file_id)
    )
    reports: list[ProcessingReport] = []
    for row in session.execute(statement):
        media_file_id, runs, words, seconds, bytes_processed, last_processed_at = row
        reports.append(
            _report_from_row(
                (runs, words, seconds, bytes_processed, last_processed_at),
                str(media_file_id),
            )
        )
    return reports


def export_reports_csv(reports: list[ProcessingReport]) -> str:
    """Eksportuje zestaw raportów do CSV z nagłówkiem."""
    output = io.StringIO(newline="")
    fieldnames = [
        "media_file_id",
        "processing_runs",
        "removed_words",
        "processing_seconds",
        "bytes_processed",
        "throughput_bytes_per_second",
        "last_processed_at",
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    for report in reports:
        writer.writerow(report.to_dict())
    return output.getvalue()
