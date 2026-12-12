"""Zestawienia wolumenu, wydajności i detekcji."""

import csv
import io
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ProcessingDetail, ProcessingMetric


@dataclass(frozen=True)
class ProcessingReport:
    media_file_id: str | None
    processing_runs: int
    removed_words: int
    processing_seconds: float
    bytes_processed: int
    output_bytes: int
    media_duration_seconds: float
    processing_ratio: float
    throughput_bytes_per_second: float
    frames: int
    faces: int
    plates: int
    text: int
    ocr_words: int
    asr_words: int
    reporter_face_frames: int
    reporter_audio_ms: int
    rtsp_delay_ms: int | None
    last_processed_at: datetime | None

    def to_dict(self, operator_id: str) -> dict[str, int | float | str | None]:
        result = asdict(self)
        if self.last_processed_at:
            last = self.last_processed_at
            result["last_processed_at"] = (
                last if last.tzinfo else last.replace(tzinfo=UTC)
            ).isoformat()
        result["generated_at"] = datetime.now(UTC).isoformat()
        result["operator_id"] = operator_id
        return result


_COUNT_KEYS = (
    "frames",
    "faces",
    "plates",
    "text",
    "ocr_words",
    "asr_words",
    "reporter_face_frames",
    "reporter_audio_ms",
)


def _summary(*leading):
    return (
        select(
            *leading,
            func.count(ProcessingMetric.id),
            func.sum(ProcessingMetric.removed_words),
            func.sum(ProcessingMetric.processing_seconds),
            func.sum(ProcessingMetric.bytes_processed),
            func.sum(ProcessingDetail.output_bytes),
            func.sum(ProcessingDetail.duration_seconds),
            *(
                func.sum(ProcessingDetail.counts[key].as_integer())
                for key in _COUNT_KEYS
            ),
            func.max(ProcessingDetail.counts["rtsp_delay_ms"].as_integer()),
            func.max(ProcessingMetric.created_at),
        )
        .select_from(ProcessingMetric)
        .outerjoin(
            ProcessingDetail,
            ProcessingDetail.media_file_id == ProcessingMetric.media_file_id,
        )
    )


def _report(row, media_id: str | None) -> ProcessingReport:
    runs, removed, seconds, uploaded, output, duration, *rest = row
    counts, delay, last = rest[:-2], rest[-2], rest[-1]
    seconds, duration, uploaded = (
        float(seconds or 0),
        float(duration or 0),
        int(uploaded or 0),
    )
    return ProcessingReport(
        media_file_id=media_id,
        processing_runs=runs,
        removed_words=int(removed or 0),
        processing_seconds=seconds,
        bytes_processed=uploaded,
        output_bytes=int(output or 0),
        media_duration_seconds=duration,
        processing_ratio=seconds / duration if duration else 0,
        throughput_bytes_per_second=uploaded / seconds if seconds else 0,
        rtsp_delay_ms=delay,
        last_processed_at=last,
        **{
            key: int(value or 0) for key, value in zip(_COUNT_KEYS, counts, strict=True)
        },
    )


def get_media_report(
    session: Session, media_file_id: UUID, *, owner_id: UUID | None = None
) -> ProcessingReport:
    statement = _summary().where(ProcessingMetric.media_file_id == media_file_id)
    if owner_id is not None:
        statement = statement.where(ProcessingMetric.owner_id == owner_id)
    return _report(session.execute(statement).one(), str(media_file_id))


def get_global_report(
    session: Session, *, owner_id: UUID | None = None
) -> ProcessingReport:
    statement = _summary()
    if owner_id is not None:
        statement = statement.where(ProcessingMetric.owner_id == owner_id)
    return _report(session.execute(statement).one(), None)


def get_all_reports(session: Session) -> list[ProcessingReport]:
    key = ProcessingMetric.media_file_id
    return [
        _report(row[1:], str(row[0]))
        for row in session.execute(_summary(key).group_by(key).order_by(key))
    ]


def export_reports_csv(reports: list[ProcessingReport], operator_id: str) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=[
            *ProcessingReport.__dataclass_fields__,
            "generated_at",
            "operator_id",
        ],
    )
    writer.writeheader()
    writer.writerows(report.to_dict(operator_id) for report in reports)
    return output.getvalue()
