"""Tests for Phase C market API performance: migration 0012, indexes, ETag/304, and cache headers."""
from __future__ import annotations

import datetime
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.db.database import Base
from backend.app.db.models import JobPosting
from backend.app.main import app
from backend.app.routers.market import market_sessions
from backend.app.services.market_service import clear_market_cache, rebuild_role_market_stats, sync_role_families_from_disk


def test_migration_0012_round_trip(tmp_path, monkeypatch):
    db_path = tmp_path / "m0012.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", url)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0011_llm_usage_and_metrics")
    command.upgrade(cfg, "head")
    command.check(cfg)


def test_market_indexes_used_in_explain_and_etag_304(tmp_path):
    db_file = tmp_path / "market_perf.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SL = sessionmaker(bind=engine)
    clear_market_cache()
    with SL() as db:
        sync_role_families_from_disk(db, mark_legacy_jobs=False)
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        for i in range(40):
            db.add(
                JobPosting(
                    id=f"perf_{i}",
                    source="remotive",
                    external_id=f"ext_{i}",
                    title=f"Backend Developer {i}",
                    normalized_title=f"backend developer {i}",
                    company="Acme",
                    location_city="Bengaluru",
                    country="IN",
                    work_mode="Remote",
                    level="Mid",
                    apply_url=f"https://example.invalid/{i}",
                    description_excerpt="Python SQL FastAPI",
                    skills_json=["Python", "SQL"],
                    content_hash=uuid.uuid4().hex[:24],
                    role_family_id="backend-developer",
                    is_active=True,
                    first_seen_at=now,
                    last_seen_at=now - datetime.timedelta(minutes=i),
                )
            )
        db.commit()
        rebuild_role_market_stats(db)

        plan_postings = "\n".join(
            str(r) for r in db.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT id FROM job_postings "
                    "WHERE is_active = 1 AND role_family_id = 'backend-developer' "
                    "ORDER BY last_seen_at DESC LIMIT 20"
                )
            ).fetchall()
        )
        plan_skills = "\n".join(
            str(r) for r in db.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT skills_json FROM job_postings "
                    "WHERE is_active = 1 AND last_seen_at >= '2026-01-01'"
                )
            ).fetchall()
        )
        assert "ix_job_postings_active_family_seen" in plan_postings or "ix_job_postings_active_family_city" in plan_postings
        assert "ix_job_postings_active_seen" in plan_skills

    app.dependency_overrides[market_sessions] = lambda: SL
    try:
        client = TestClient(app)
        r1 = client.get("/api/market/roles")
        assert r1.status_code == 200
        assert "etag" in r1.headers
        assert "max-age=60" in r1.headers.get("cache-control", "")
        etag = r1.headers["etag"]

        r2 = client.get("/api/market/roles", headers={"If-None-Match": etag})
        assert r2.status_code == 304
        assert r2.headers.get("etag") == etag
    finally:
        app.dependency_overrides.pop(market_sessions, None)
        clear_market_cache()
        engine.dispose()
