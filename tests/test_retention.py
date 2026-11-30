"""Testy usuwania wygasłych plików, manifestów i metadanych."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select

from app.crypto_retention.retention_job import run_retention_job_once
from app.models import AuditLog, MediaFile, MediaStatus, ProcessingMetric


def test_expired_media_and_reversible_manifest_are_deleted(
    session_factory,
    tmp_path: Path,
) -> None:
    """Po TTL znikają plik, rekord i szyfrowany manifest; audyt pozostaje."""
    owner_id = uuid4()
    expired_path = tmp_path / "expired.mp4"
    active_path = tmp_path / "active.mp4"
    expired_path.write_bytes(b"expired")
    active_path.write_bytes(b"active")

    with session_factory() as session:
        expired = MediaFile(
            owner_id=owner_id,
            original_filename="expired.mp4",
            storage_key="expired.mp4",
            content_type="video/mp4",
            file_size_bytes=7,
            retention_seconds=5,
            status=MediaStatus.COMPLETED,
            created_at=datetime.now(UTC) - timedelta(seconds=10),
        )
        active = MediaFile(
            owner_id=owner_id,
            original_filename="active.mp4",
            storage_key="active.mp4",
            content_type="video/mp4",
            file_size_bytes=6,
            retention_seconds=7 * 24 * 60 * 60,
            status=MediaStatus.COMPLETED,
            created_at=datetime.now(UTC),
        )
        session.add_all([expired, active])
        session.flush()
        expired_id = expired.id
        active_id = active.id
        session.add(
            ProcessingMetric(
                media_file_id=expired_id,
                owner_id=owner_id,
                bytes_processed=7,
                removed_words=0,
                processing_seconds=0.1,
                reversible_manifest=[
                    {
                        "category": "FACE",
                        "ciphertext": "encrypted",
                        "associated_data": f"face:{expired_id}:0:1",
                    }
                ],
            )
        )
        session.commit()

    deleted = run_retention_job_once(
        session_factory=lambda: session_factory(),
        storage_root=tmp_path,
    )

    assert deleted == 1
    assert not expired_path.exists()
    assert active_path.exists()
    with session_factory() as session:
        assert session.get(MediaFile, expired_id) is None
        metric_count = session.scalar(
            select(func.count(ProcessingMetric.id)).where(
                ProcessingMetric.media_file_id == expired_id
            )
        )
        assert metric_count == 0
        assert session.get(MediaFile, active_id) is not None
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "media_file.retention_deleted"
            )
        )
        assert audit is not None
        assert audit.target_id == expired_id
