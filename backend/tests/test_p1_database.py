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


@pytest.mark.skipif(
    not __import__("os").environ.get("TEST_POSTGRES_URL"),
    reason="Set TEST_POSTGRES_URL to run live PostgreSQL 16 migration script + sequence sync verification.",
)
def test_postgres_migration_script_live_roundtrip(tmp_path):
    """Live PostgreSQL 16 end-to-end test: dry-run, real copy, JSON/bool fidelity, and ID sequence sync."""
    import json
    import os
    from sqlalchemy import text

    pg_url = normalize_database_url(os.environ["TEST_POSTGRES_URL"])
    src_db = tmp_path / "live_pg_src.db"
    src_url = f"sqlite:///{src_db.as_posix()}"

    src_cfg = Config(str(ALEMBIC_INI), stdout=io.StringIO())
    src_cfg.set_main_option("sqlalchemy.url", src_url)
    command.upgrade(src_cfg, "head")

    pg_cfg = Config(str(ALEMBIC_INI), stdout=io.StringIO())
    pg_cfg.set_main_option("sqlalchemy.url", pg_url)
    command.downgrade(pg_cfg, "base")
    command.upgrade(pg_cfg, "head")

    conn = sqlite3.connect(str(src_db))
    conn.execute(
        "INSERT INTO companies (id, name, industry, description) VALUES ('comp_pg', 'PG Co', 'Software', 'Test')"
    )
    conn.execute(
        "INSERT INTO jobs (id, title, company, company_id, required_skills, preferred_skills, min_experience_years, education_levels, skill_weights, question_domains, pass_threshold) "
        "VALUES ('job_pg', 'Data Engineer', 'PG Co', 'comp_pg', ?, '[]', 1, '[]', '{}', ?, 0.6)",
        (json.dumps(["Python", "PostgreSQL"]), json.dumps(["Databases"])),
    )
    conn.execute(
        "INSERT INTO users (id, email, password_hash, full_name, role, is_active, email_verified, must_change_password, failed_login_attempts, token_version) "
        "VALUES ('usr_pg', 'pg@example.com', 'hash_pg', 'PG User', 'candidate', 1, 1, 1, 0, 0)"
    )
    conn.execute(
        "INSERT INTO resumes (id, user_id, original_filename, storage_key, mime_type, file_size_bytes, sha256_hash, is_active) "
        "VALUES ('res_pg', 'usr_pg', 'cv.pdf', 'resumes/res_pg.pdf', 'application/pdf', 1024, 'abc123', 1)"
    )
    conn.execute(
        "INSERT INTO sessions (id, job_id, candidate_user_id, candidate_name, interview_mode, screening_fit, screening_status, screening_details, interview_status) "
        "VALUES ('sess_pg', 'job_pg', 'usr_pg', 'PG User', 'self_practice', 82.5, 'PASSED', ?, 'ANALYZED')",
        (json.dumps({"matched": ["Python"], "nested": {"ok": True}}),),
    )
    conn.execute(
        "INSERT INTO proctoring_events (id, session_id, t_start, t_end, category, type, severity, points_deducted, reason) "
        "VALUES (42, 'sess_pg', 1.0, 3.0, 'Eye Contact', 'LOOK_AWAY', 'LOW', 1.0, 'Sample event')"
    )
    conn.execute(
        "INSERT INTO reports (id, session_id, overall_score, grade, readiness_label, category_scores, summary) "
        "VALUES (10, 'sess_pg', 84.0, 'A', 'Ready', ?, ?)",
        (json.dumps({"technical": 85}), json.dumps({"domain_breakdown": [{"domain": "Databases", "score": 85}]})),
    )
    conn.commit()
    conn.close()

    # Dry-run writes nothing
    dry = migrate_database(src_db, pg_url, dry_run=True)
    assert dry["users"]["source"] == 1 and dry["users"]["target"] == -1

    # Real copy preserves counts and IDs
    report = migrate_database(src_db, pg_url, dry_run=False, truncate=True)
    for tbl in ("companies", "jobs", "users", "resumes", "sessions", "proctoring_events", "reports"):
        assert report[tbl] == {"source": 1, "target": 1}, f"Mismatch on {tbl}: {report[tbl]}"

    eng = create_engine(pg_url)
    try:
        with eng.begin() as pg_conn:
            u = pg_conn.execute(
                text("SELECT is_active, must_change_password FROM users WHERE id = 'usr_pg'")
            ).fetchone()
            assert u[0] is True and u[1] is True

            s = pg_conn.execute(
                text("SELECT screening_details FROM sessions WHERE id = 'sess_pg'")
            ).fetchone()
            assert s[0]["nested"]["ok"] is True

            # Verify sequence sync: new autoincrement inserts must NOT collide with id=42 / id=10
            new_ev_id = pg_conn.execute(
                text(
                    "INSERT INTO proctoring_events (session_id, t_start, t_end, category, type, severity, points_deducted, reason) "
                    "VALUES ('sess_pg', 4.0, 5.0, 'Eye Contact', 'LOOK_AWAY', 'LOW', 0.5, 'Post-migration') RETURNING id"
                )
            ).scalar()
            assert int(new_ev_id) > 42

            # Refuses second report on same session only if session_id reused; insert second session+report for PK check
            pg_conn.execute(
                text(
                    "INSERT INTO sessions (id, job_id, candidate_user_id, candidate_name, interview_mode, screening_fit, screening_status, interview_status) "
                    "VALUES ('sess_pg_2', 'job_pg', 'usr_pg', 'PG User', 'self_practice', 70.0, 'PASSED', 'ANALYZED')"
                )
            )
            new_rep_id = pg_conn.execute(
                text(
                    "INSERT INTO reports (session_id, overall_score, grade, readiness_label, category_scores, summary) "
                    "VALUES ('sess_pg_2', 75.0, 'B', 'Ready', '{}'::json, '{}'::json) RETURNING id"
                )
            ).scalar()
            assert int(new_rep_id) > 10
    finally:
        eng.dispose()
