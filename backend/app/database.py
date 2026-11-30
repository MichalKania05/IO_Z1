"""Konfiguracja połączenia z bazą danych i zależność sesji FastAPI."""

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    """Wspólna klasa bazowa modeli SQLAlchemy."""


engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """Udostępnia sesję bazy danych i zamyka ją po zakończeniu żądania."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
