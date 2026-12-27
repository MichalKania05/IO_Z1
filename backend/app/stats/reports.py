"""Zestawienia wolumenu, wydajności i detekcji."""

import io
import math
import os
import unicodedata
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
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


def _register_report_font() -> tuple[str, str, bool]:
    regular_name, bold_name = "ReportSans", "ReportSans-Bold"
    registered_fonts = pdfmetrics.getRegisteredFontNames()
    if regular_name in registered_fonts:
        return (
            regular_name,
            bold_name if bold_name in registered_fonts else regular_name,
            True,
        )

    windows_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        (windows_fonts / "arial.ttf", windows_fonts / "arialbd.ttf"),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ),
        (
            Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
        ),
        (
            Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
            Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        ),
    )
    for regular_path, bold_path in candidates:
        if not regular_path.is_file():
            continue
        pdfmetrics.registerFont(TTFont(regular_name, str(regular_path)))
        if bold_path.is_file():
            pdfmetrics.registerFont(TTFont(bold_name, str(bold_path)))
        else:
            bold_name = regular_name
        pdfmetrics.registerFontFamily(
            regular_name,
            normal=regular_name,
            bold=bold_name,
            italic=regular_name,
            boldItalic=bold_name,
        )
        return regular_name, bold_name, True

    return "Helvetica", "Helvetica-Bold", False


def _pdf_text(value: object, *, unicode_font: bool) -> str:
    text = str(value)
    if unicode_font:
        return text
    text = text.replace("Ł", "L").replace("ł", "l")
    return "".join(
        character
        for character in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(character)
    )


def _format_pdf_number(value: int | float, *, decimals: int = 0) -> str:
    if isinstance(value, float) and not math.isfinite(value):
        return "Brak danych"
    formatted = f"{value:,.{decimals}f}"
    return formatted.replace(",", "\u00a0").replace(".", ",")


def _format_pdf_bytes(value: int | float, *, per_second: bool = False) -> str:
    amount = float(value)
    unit = "B"
    for candidate in ("KB", "MB", "GB", "TB"):
        if amount < 1024:
            break
        amount /= 1024
        unit = candidate
    suffix = "/s" if per_second else ""
    return f"{_format_pdf_number(amount, decimals=1)} {unit}{suffix}"


def _format_pdf_duration(seconds: int | float) -> str:
    if isinstance(seconds, float) and not math.isfinite(seconds):
        return "Brak danych"
    if seconds < 60:
        return f"{_format_pdf_number(seconds, decimals=1)} s"
    minutes = int(seconds // 60)
    remaining = seconds - minutes * 60
    return f"{minutes} min {_format_pdf_number(remaining, decimals=1)} s"


def _format_pdf_datetime(value: datetime | None) -> str:
    if value is None:
        return "Brak danych"
    normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    return normalized.astimezone(UTC).strftime("%d.%m.%Y %H:%M:%S UTC")


def export_reports_pdf(reports: list[ProcessingReport], operator_id: str) -> bytes:
    """Tworzy czytelny raport PDF z kompletem metryk przetwarzania."""
    regular_font, bold_font, unicode_font = _register_report_font()
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Title"],
        fontName=bold_font,
        fontSize=19,
        leading=24,
        textColor=colors.HexColor("#174f4a"),
        alignment=0,
        spaceAfter=5 * mm,
    )
    subtitle_style = ParagraphStyle(
        "ReportSubtitle",
        parent=styles["Normal"],
        fontName=regular_font,
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#53666c"),
        spaceAfter=4 * mm,
    )
    header_style = ParagraphStyle(
        "ReportHeader",
        parent=styles["Normal"],
        fontName=bold_font,
        fontSize=8.5,
        leading=11,
        textColor=colors.white,
    )
    section_style = ParagraphStyle(
        "ReportSection",
        parent=styles["Normal"],
        fontName=bold_font,
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#174f4a"),
    )
    label_style = ParagraphStyle(
        "ReportLabel",
        parent=styles["Normal"],
        fontName=regular_font,
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#41545b"),
    )
    value_style = ParagraphStyle(
        "ReportValue",
        parent=label_style,
        fontName=bold_font,
        textColor=colors.HexColor("#20363d"),
    )

    output = io.BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=17 * mm,
        bottomMargin=17 * mm,
        title="Raport statystyk przetwarzania",
        author="Pracownia prywatności",
    )
    story = [
        Paragraph(
            _pdf_text("Raport statystyk przetwarzania", unicode_font=unicode_font),
            title_style,
        ),
        Paragraph(
            _pdf_text(
                f"Liczba raportów: {len(reports)} - Wygenerowano: "
                f"{_format_pdf_datetime(datetime.now(UTC))}",
                unicode_font=unicode_font,
            ),
            subtitle_style,
        ),
    ]

    rows = [[
        Paragraph(_pdf_text("Metryka", unicode_font=unicode_font), header_style),
        Paragraph(_pdf_text("Wartość", unicode_font=unicode_font), header_style),
    ]]
    section_rows: list[int] = []

    def add_section(title: str, entries: list[tuple[str, object]]) -> None:
        section_rows.append(len(rows))
        rows.append(
            [
                Paragraph(_pdf_text(title, unicode_font=unicode_font), section_style),
                "",
            ]
        )
        for label, value in entries:
            rows.append(
                [
                    Paragraph(
                        escape(_pdf_text(label, unicode_font=unicode_font)),
                        label_style,
                    ),
                    Paragraph(
                        escape(_pdf_text(value, unicode_font=unicode_font)),
                        value_style,
                    ),
                ]
            )

    for report in reports:
        add_section(
            "Zakres i wykonanie",
            [
                ("Identyfikator pliku", report.media_file_id or "Raport globalny"),
                ("Liczba przetwarzań", _format_pdf_number(report.processing_runs)),
                ("Ostatnie przetwarzanie", _format_pdf_datetime(report.last_processed_at)),
                ("Operator", operator_id),
            ],
        )
        add_section(
            "Czas i wolumen",
            [
                ("Czas przetwarzania", _format_pdf_duration(report.processing_seconds)),
                ("Długość materiału", _format_pdf_duration(report.media_duration_seconds)),
                (
                    "Czas przetwarzania / długość materiału",
                    f"{_format_pdf_number(report.processing_ratio, decimals=2)} x",
                ),
                ("Dane wejściowe", _format_pdf_bytes(report.bytes_processed)),
                ("Dane wyjściowe", _format_pdf_bytes(report.output_bytes)),
                (
                    "Przepustowość",
                    _format_pdf_bytes(
                        report.throughput_bytes_per_second, per_second=True
                    ),
                ),
                ("Wyciszone słowa", _format_pdf_number(report.removed_words)),
            ],
        )
        add_section(
            "Detekcja i reporter",
            [
                ("Przetworzone klatki", _format_pdf_number(report.frames)),
                ("Wykryte twarze", _format_pdf_number(report.faces)),
                ("Wykryte tablice", _format_pdf_number(report.plates)),
                ("Regiony tekstu", _format_pdf_number(report.text)),
                ("Słowa OCR", _format_pdf_number(report.ocr_words)),
                ("Słowa ASR", _format_pdf_number(report.asr_words)),
                ("Klatki reportera", _format_pdf_number(report.reporter_face_frames)),
                ("Głos reportera", f"{_format_pdf_number(report.reporter_audio_ms)} ms"),
                (
                    "Maksymalne opóźnienie RTSP",
                    "Brak danych"
                    if report.rtsp_delay_ms is None
                    else f"{_format_pdf_number(report.rtsp_delay_ms)} ms",
                ),
            ],
        )

    table = Table(
        rows,
        colWidths=[92 * mm, 82 * mm],
        repeatRows=1,
        hAlign="LEFT",
    )
    table_styles = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#286f60")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8e2e0")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        (
            "ROWBACKGROUNDS",
            (0, 1),
            (-1, -1),
            [colors.white, colors.HexColor("#f5f8f7")],
        ),
    ]
    for row_index in section_rows:
        table_styles.extend(
            [
                ("SPAN", (0, row_index), (-1, row_index)),
                ("BACKGROUND", (0, row_index), (-1, row_index), colors.HexColor("#e8f1ee")),
            ]
        )
    table.setStyle(TableStyle(table_styles))
    story.extend([Spacer(1, 2 * mm), table])
    document.build(story)
    return output.getvalue()
