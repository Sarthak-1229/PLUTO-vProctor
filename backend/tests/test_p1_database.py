"""Tests for P1 PostgreSQL pooling, migration 0006 indexes, sync gating, and data migration script."""
from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from backend.app.config import Settings
from backend.app.db.database import build_engine_kwargs, normalize_database_url
from scripts.migrate_sqlite_to_postgres import migrate_database

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
ALEMBIC_INI = ROOT_DIR / "alembic.ini"


def test_normalize_database_url_and_pooling_kwargs():
    assert normalize_database_url("postgres://u:p@h:5432/db") == "postgresql+psycopg://u:p@h:5432/db"
    assert normalize_database_url("postgresql://u:p@h:5432/db") == "postgresql+psycopg://u:p@h:5432/db"
    assert normalize_database_url("sqlite:////tmp/a.db") == "sqlite:////tmp/a.db"

    pg_kw = build_engine_kwargs("postgresql+psycopg://u:p@h:5432/db")
    assert pg_kw["pool_size"] == 10
    assert pg_kw["max_overflow"] == 10
    assert pg_kw["pool_pre_ping"] is True
    assert pg_kw["pool_recycle"] == 1800

    sq_kw = build_engine_kwargs("sqlite:////tmp/a.db")
    assert sq_kw["connect_args"] == {"check_same_thread": False}
    assert "pool_size" not in sq_kw


def test_sqlite_sync_and_datastore_mirror_disabled_on_postgres():
    pg_settings = Settings(DATABASE_URL="postgresql://u:p@h:5432/pluto")
    assert pg_settings.is_sqlite is False
    assert pg_settings.sqlite_stratus_sync_enabled is False
    assert pg_settings.datastore_mirror_enabled is False

    pg_opt_in = Settings(DATABASE_URL="postgresql://u:p@h:5432/pluto", ENABLE_DATASTORE_MIRROR=True)
    assert pg_opt_in.datastore_mirror_enabled is True
    assert pg_opt_in.sqlite_stratus_sync_enabled is False

    sq_settings = Settings(DATABASE_URL="sqlite:////tmp/pluto.db")
    assert sq_settings.is_sqlite is True
    assert sq_settings.sqlite_stratus_sync_enabled is True
    assert sq_settings.datastore_mirror_enabled is True


def test_alembic_0006_upgrade_downgrade_roundtrip(tmp_path):
    db_file = tmp_path / "p1_indexes.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(ALEMBIC_INI), stdout=io.StringIO())
    cfg.set_main_option("sqlalchemy.url", db_url)

    expected = {
        "sessions": "ix_sessions_candidate_user_id_created_at",
        "proctoring_events": "ix_proctoring_events_session_id_t_start",
        "external_job_postings": "ix_external_job_postings_active_mapped",
    }

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    try:
        insp = inspect(eng)
        for table, ix_name in expected.items():
            names = {ix["name"] for ix in insp.get_indexes(table)}
            assert ix_name in names, f"Missing {ix_name} on {table}"
    finally:
        eng.dispose()

    command.downgrade(cfg, "0005_ext_jobs_and_pwd_flag")
    eng = create_engine(db_url)
    try:
        insp = inspect(eng)
        for table, ix_name in expected.items():
            names = {ix["name"] for ix in insp.get_indexes(table)}
            assert ix_name not in names, f"Expected {ix_name} dropped on {table}"
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_migrate_sqlite_to_postgres_dry_run_and_copy_preserves_ids(tmp_path):
    src_db = tmp_path / "src.db"
    dst_db = tmp_path / "dst.db"
    src_url = f"sqlite:///{src_db.as_posix()}"
    dst_url = f"sqlite:///{dst_db.as_posix()}"

    for u in (src_url, dst_url):
        cfg = Config(str(ALEMBIC_INI), stdout=io.StringIO())
        cfg.set_main_option("sqlalchemy.url", u)
        command.upgrade(cfg, "head")

    conn = sqlite3.connect(str(src_db))
    conn.execute(
        "INSERT INTO companies (id, name, industry, description) VALUES ('comp_1', 'Acme Test', 'Software', 'Test org')"
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, company_id, required_skills, preferred_skills, min_experience_years, education_levels, skill_weights, question_domains, pass_threshold) "
        "VALUES ('job_1', 'Backend Engineer', 'Acme Test', 'comp_1', '[]', '[]', 0, '[]', '{}', '[]', 0.5)"
    )
    conn.execute(
        "INSERT INTO users (id, email, password_hash, full_name, role, is_active, email_verified, must_change_password, failed_login_attempts, token_version) "
        "VALUES ('usr_1', 'mig@example.com', 'hash_val', 'Mig User', 'candidate', 1, 1, 0, 0, 0)"
    )
    conn.commit()
    conn.close()

    # Dry run does not write to destination
    dry = migrate_database(src_db, dst_url, dry_run=True)
    assert dry["users"]["source"] == 1
    assert dry["users"]["target"] == -1

    # Live copy preserves exact IDs and row counts
    report = migrate_database(src_db, dst_url, dry_run=False)
    assert report["companies"] == {"source": 1, "target": 1}
    assert report["jobs"] == {"source": 1, "target": 1}
    assert report["users"] == {"source": 1, "target": 1}

    dst_conn = sqlite3.connect(str(dst_db))
    row = dst_conn.execute("SELECT id, email FROM users WHERE id='usr_1'").fetchone()
    dst_conn.close()
    assert row == ("usr_1", "mig@example.com")

    # Refuses to overwrite non-empty target without explicit --truncate
    with pytest.raises(RuntimeError, match="non-empty"):
        migrate_database(src_db, dst_url, dry_run=False, truncate=False)
