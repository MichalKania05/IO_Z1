"""Ustawienia aplikacji, wczytywane ze zmiennych środowiskowych."""

import base64
import binascii
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_RETENTION_SECONDS = 5
MAX_RETENTION_SECONDS = 7 * 24 * 60 * 60


class Settings(BaseSettings):
    """Konfiguracja backendu i obsługiwanych parametrów wejściowych."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "System pseudonimizacji"
    environment: str = "development"
    default_language: Literal["pl", "en"] = "pl"

    database_url: str

    jwt_secret_key: SecretStr
    jwt_issuer: str = "pseudonymizer"
    jwt_audience: str = "pseudonymizer-api"
    jwt_access_token_minutes: int = Field(default=15, ge=1, le=60)
    aes_256_key_base64: SecretStr
    bootstrap_token: SecretStr | None = None
    default_admin_username: str = "admin"
    default_admin_password: SecretStr | None = None
    default_admin_totp_secret: SecretStr | None = None

    max_upload_size_bytes: int = Field(default=2_000_000_000, ge=1_000_000)
    max_media_duration_seconds: int = Field(default=1800, ge=1, le=1800)
    min_video_width: int = Field(default=1280, ge=1, le=3840)
    min_video_height: int = Field(default=720, ge=1, le=2160)
    max_video_width: int = Field(default=3840, ge=1, le=3840)
    max_video_height: int = Field(default=2160, ge=1, le=2160)
    supported_file_extensions: tuple[str, ...] = ("mp4", "mov", "mp3")
    supported_video_codecs: tuple[str, ...] = ("h264", "h265")
    supported_languages: tuple[str, ...] = ("pl", "en")
    rtsp_enabled: bool = True
    rtsp_allowed_hosts: tuple[str, ...] = ()
    rtsp_io_timeout_seconds: int = Field(default=15, ge=1, le=15)
    ffmpeg_binary: str = "ffmpeg"
    ffprobe_binary: str = "ffprobe"
    face_target_recall: float = Field(default=0.97, ge=0.0, le=1.0)
    text_target_recall: float = Field(default=0.95, ge=0.0, le=1.0)
    voice_max_wer: float = Field(default=0.90, ge=0.0, le=1.0)

    default_retention_seconds: int = Field(
        default=86400,
        ge=MIN_RETENTION_SECONDS,
        le=MAX_RETENTION_SECONDS,
    )
    retention_scan_interval_seconds: int = Field(default=1, ge=1, le=3600)
    media_storage_root: Path = Path("storage/media")
    media_work_root: Path | None = None
    model_directory: Path = Path("models")
    inference_threads: int = Field(default=2, ge=1, le=16)
    yolo_image_size: int = Field(default=640, ge=320, le=1280, multiple_of=32)
    reporter_consents_path: Path | None = None
    tesseract_binary: str = "tesseract"
    rtsp_output_url: SecretStr | None = None
    rtsp_segment_seconds: int = Field(default=2, ge=1, le=4)
    rtsp_fps: int = Field(default=5, ge=1, le=30)

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        """Wymaga długości klucza JWT co najmniej 32 bajtów."""
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET_KEY musi mieć co najmniej 32 bajty.")
        return value

    @field_validator("aes_256_key_base64")
    @classmethod
    def validate_aes_key(cls, value: SecretStr) -> SecretStr:
        """Sprawdza, czy klucz AES jest poprawnym Base64 dla dokładnie 32 bajtów."""
        try:
            key = base64.b64decode(value.get_secret_value(), validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError("AES_256_KEY_BASE64 musi być poprawnym Base64.") from error
        if len(key) != 32:
            raise ValueError("AES_256_KEY_BASE64 musi kodować dokładnie 32 bajty.")
        return value


settings = Settings()
