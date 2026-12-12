"""Modele relacyjnej bazy danych systemu."""

from datetime import UTC, datetime
from enum import Enum
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum as SqlEnum,
    Integer,
    JSON,
    String,
    Uuid,
    Float,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.config import MAX_RETENTION_SECONDS, MIN_RETENTION_SECONDS, settings
from app.database import Base


def utc_now() -> datetime:
    """Zwraca bieżący czas UTC dla znaczników czasu w bazie."""
    return datetime.now(UTC)


class PseudonymizationCategory(str, Enum):
    """Rodzaj danych objętych regułą pseudonimizacji."""

    FACE = "FACE"
    TXT = "TXT"
    VOICE = "VOICE"


class MediaStatus(str, Enum):
    """Stan pliku w cyklu jego obsługi."""

    UPLOADED = "uploaded"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    EXPIRED = "expired"


class MediaFile(Base):
    """Metadane pliku źródłowego lub wynikowego; zawartość jest poza bazą."""

    __tablename__ = "media_files"
    __table_args__ = (
        CheckConstraint("file_size_bytes >= 0", name="ck_media_file_size_nonnegative"),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="ck_media_duration_nonnegative",
        ),
        CheckConstraint(
            f"retention_seconds >= {MIN_RETENTION_SECONDS} "
            f"AND retention_seconds <= {MAX_RETENTION_SECONDS}",
            name="ck_media_retention_range",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retention_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=settings.default_retention_seconds
    )
    width_px: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height_px: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[MediaStatus] = mapped_column(
        SqlEnum(MediaStatus, name="media_status", native_enum=False),
        nullable=False,
        default=MediaStatus.UPLOADED,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ConfigRule(Base):
    """Reguła dla kategorii danych z ograniczonym okresem retencji."""

    __tablename__ = "config_rules"
    __table_args__ = (
        CheckConstraint(
            f"retention_seconds >= {MIN_RETENTION_SECONDS} "
            f"AND retention_seconds <= {MAX_RETENTION_SECONDS}",
            name="ck_config_rule_retention_range",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[PseudonymizationCategory] = mapped_column(
        SqlEnum(
            PseudonymizationCategory,
            name="pseudonymization_category",
            native_enum=False,
        ),
        nullable=False,
    )
    retention_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=settings.default_retention_seconds
    )
    enabled: Mapped[bool] = mapped_column(nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class AuditLog(Base):
    """Ślad audytowy; pole szczegółów nie powinno zawierać danych osobowych."""

    __tablename__ = "audit_logs"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    actor: Mapped[str | None] = mapped_column(String(255), nullable=True)
    target_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    target_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    details: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class UserAccount(Base):
    """Konto lokalne do logowania."""

    __tablename__ = "user_accounts"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    totp_secret_ciphertext: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default="",
    )
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class BootstrapState(Base):
    """Unikalne roszczenie uniemożliwiające równoległy bootstrap wielu adminów."""

    __tablename__ = "bootstrap_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)


class ProcessingMetric(Base):
    """Zagregowane metryki pojedynczego przebiegu, bez treści mediów."""

    __tablename__ = "processing_metrics"
    __table_args__ = (
        CheckConstraint("bytes_processed >= 0", name="ck_metric_bytes_nonnegative"),
        CheckConstraint("removed_words >= 0", name="ck_metric_words_nonnegative"),
        CheckConstraint(
            "processing_seconds >= 0",
            name="ck_metric_duration_nonnegative",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    media_file_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    owner_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    bytes_processed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    removed_words: Mapped[int] = mapped_column(Integer, nullable=False)
    processing_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    reversible_manifest: Mapped[list[dict[str, str]] | None] = mapped_column(
        JSON, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class TotpUse(Base):
    """Ostatni wykorzystany przedział TOTP."""

    __tablename__ = "totp_uses"

    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    counter: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ProcessingDetail(Base):
    """Metryki i odwołanie do zaszyfrowanego oryginału."""

    __tablename__ = "processing_details"

    media_file_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    original_storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    counts: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False)
