"""SQLAlchemy database engine and session management (SQLite local / PostgreSQL production)."""
from typing import Any, Dict

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from backend.app.config import settings


def normalize_database_url(raw_url: str) -> str:
    """Normalize postgres:// and postgresql:// URIs to SQLAlchemy Psycopg 3 driver URL."""
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def build_engine_kwargs(db_url: str) -> Dict[str, Any]:
    """Build SQLAlchemy engine kwargs tuned for SQLite vs pooled PostgreSQL."""
    if db_url.startswith("sqlite"):
        return {"connect_args": {"check_same_thread": False}, "echo": False}
    return {
        "pool_size": int(getattr(settings, "DB_POOL_SIZE", 10)),
        "max_overflow": int(getattr(settings, "DB_MAX_OVERFLOW", 10)),
        "pool_pre_ping": True,
        "pool_recycle": int(getattr(settings, "DB_POOL_RECYCLE", 1800)),
        "echo": False,
    }


db_url = normalize_database_url(settings.DATABASE_URL)
engine = create_engine(db_url, **build_engine_kwargs(db_url))

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """FastAPI dependency for database session lifecycle."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
