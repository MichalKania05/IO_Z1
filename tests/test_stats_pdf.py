"""Testy eksportu raportów statystyk do PDF."""

from datetime import UTC, datetime

from app.stats.reports import ProcessingReport, export_reports_pdf


def test_processing_report_exports_as_pdf() -> None:
    report = ProcessingReport(
        media_file_id="media-123",
        processing_runs=1,
        removed_words=2,
        processing_seconds=3.5,
        bytes_processed=4096,
        output_bytes=2048,
        media_duration_seconds=10,
        processing_ratio=0.35,
        throughput_bytes_per_second=4096 / 3.5,
        frames=50,
        faces=3,
        plates=1,
        text=4,
        ocr_words=12,
        asr_words=20,
        reporter_face_frames=8,
        reporter_audio_ms=1500,
        rtsp_delay_ms=250,
        last_processed_at=datetime(2026, 1, 2, tzinfo=UTC),
    )

    pdf = export_reports_pdf([report], "operator-123")

    assert pdf.startswith(b"%PDF-")
    assert pdf.rstrip().endswith(b"%%EOF")


def test_empty_report_list_exports_as_pdf() -> None:
    pdf = export_reports_pdf([], "operator-123")

    assert pdf.startswith(b"%PDF-")
    assert pdf.rstrip().endswith(b"%%EOF")
