"""Wspólna konfiguracja bezpieczna dla testowej bazy i sekretów."""

import base64
import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
sys.path.insert(0, str(BACKEND_ROOT))

# Wartości są wyłącznie testowe i nadpisują ewentualny plik .env projektu.
os.environ.update(
    {
        "DATABASE_URL": "sqlite://",
        "ENVIRONMENT": "test",
        "JWT_SECRET_KEY": "test-only-jwt-secret-key-not-for-production-000000000",
        "AES_256_KEY_BASE64": base64.b64encode(bytes(range(32))).decode("ascii"),
        "RTSP_ALLOWED_HOSTS": '["camera.test"]',
    }
)


@pytest.fixture
def session_factory(tmp_path: Path):
    """Tworzy odizolowaną bazę SQLite z kompletnym schematem testowym."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base
    import app.models  # noqa: F401

    engine = create_engine(f"sqlite:///{tmp_path.joinpath('test.sqlite').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()
