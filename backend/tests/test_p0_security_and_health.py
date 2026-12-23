"""Tests for P0 security cleanup, Alembic 0005 downgrade, rate limiter, and admin health-detail."""
from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

from backend.app.config import Settings, settings
from backend.app.db.bootstrap import _ensure_bootstrap_admin, _seed_default_users
from backend.app.db.database import SessionLocal
from backend.app.db.models import User
from backend.app.main import app
from backend.app.services.admin_bootstrap import bootstrap_admin_user
from backend.app.services.health_telemetry import HealthTelemetry
from backend.app.services.security_service import (
    ExternalRateLimiterStub,
    InMemoryRateLimiter,
    get_rate_limiter,
    reset_rate_limits,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
ALEMBIC_INI = ROOT_DIR / "alembic.ini"


def _login(client: TestClient, email: str, password: str, *, admin: bool = False) -> str:
    ep = "/api/auth/admin/login" if admin else "/api/auth/login"
    res = client.post(ep, json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def test_alembic_0005_downgrade_and_reupgrade(tmp_path):
    """Migration 0005 creates external_job_postings + must_change_password and cleanly downgrades."""
    db_file = tmp_path / "roundtrip.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(ALEMBIC_INI), stdout=io.StringIO())
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    try:
        insp = inspect(eng)
        assert "external_job_postings" in insp.get_table_names()
        user_cols = {c["name"] for c in insp.get_columns("users")}
        assert "must_change_password" in user_cols
    finally:
        eng.dispose()

    command.downgrade(cfg, "0004_phase3_rooms_signaling")
    eng = create_engine(db_url)
    try:
        insp = inspect(eng)
        assert "external_job_postings" not in insp.get_table_names()
        user_cols = {c["name"] for c in insp.get_columns("users")}
        assert "must_change_password" not in user_cols
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_demo_credentials_enabled_only_when_environment_local(monkeypatch):
    client = TestClient(app)
    monkeypatch.delenv("X_ZOHO_CATALYST_LISTEN_PORT", raising=False)

    for env_name, expected in (("local", True), ("development", False), ("staging", False), ("production", False)):
        monkeypatch.setattr(settings, "ENVIRONMENT", env_name)
        res = client.get("/api/auth/config")
        assert res.status_code == 200
        assert res.json()["demo_credentials_enabled"] is expected


def test_seed_default_users_gated_to_local_and_env_passwords(monkeypatch):
    db = SessionLocal()
    try:
        monkeypatch.delenv("X_ZOHO_CATALYST_LISTEN_PORT", raising=False)
        monkeypatch.setattr(settings, "ENVIRONMENT", "development")
        monkeypatch.setattr(settings, "DEMO_ADMIN_PASSWORD", "LocalTestPw!123")
        assert _seed_default_users(db) == 0

        monkeypatch.setattr(settings, "ENVIRONMENT", "local")
        monkeypatch.setattr(settings, "DEMO_ADMIN_PASSWORD", "")
        monkeypatch.setattr(settings, "DEMO_CANDIDATE_PASSWORD", "")
        assert _seed_default_users(db) == 0
    finally:
        db.close()


def test_staging_bootstrap_forces_password_change_and_preserves_changed_password(monkeypatch):
    db = SessionLocal()
    email = "p0_boot_admin@example.com"
    try:
        monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
        monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_EMAIL", email)
        monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_PASSWORD", "InitSecretPw!99")

        assert _ensure_bootstrap_admin(db) is True
        admin = db.query(User).filter(User.email == email).first()
        assert admin is not None
        assert admin.must_change_password is True

        client = TestClient(app)
        token = _login(client, email, "InitSecretPw!99", admin=True)
        headers = {"Authorization": f"Bearer {token}"}

        # Blocked from admin routes until password changed
        blocked = client.get("/api/admin/health/detail", headers=headers)
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "password_change_required"

        # Change password clears flag
        ch = client.post(
            "/api/auth/change-password",
            headers=headers,
            json={"current_password": "InitSecretPw!99", "new_password": "NewStrongPw!2026"},
        )
        assert ch.status_code == 200, ch.text
        assert ch.json()["user"]["must_change_password"] is False

        # Re-running bootstrap does NOT overwrite the changed password
        assert _ensure_bootstrap_admin(db) is False

        # Old token revoked; new login works and reaches health/detail
        assert client.get("/api/admin/health/detail", headers=headers).status_code == 401
        new_token = _login(client, email, "NewStrongPw!2026", admin=True)
        ok = client.get("/api/admin/health/detail", headers={"Authorization": f"Bearer {new_token}"})
        assert ok.status_code == 200
        body = ok.json()
        for key in ("llm_ok", "asr_ok", "embedding_backend", "fallback_counts"):
            assert key in body
    finally:
        user = db.query(User).filter(User.email == email).first()
        if user:
            db.delete(user)
            db.commit()
        db.close()


def test_live_jobs_refresh_requires_admin_and_rate_limits():
    reset_rate_limits()
    client = TestClient(app)
    db = SessionLocal()
    try:
        # Anonymous blocked
        assert client.post("/api/jobs/live/refresh").status_code == 401

        # Candidate blocked
        cand_reg = client.post(
            "/api/auth/register",
            json={"email": "p0_cand@example.com", "password": "CandStrongPw!123", "full_name": "P0 Candidate"},
        )
        assert cand_reg.status_code in (201, 409)
        cand_token = _login(client, "p0_cand@example.com", "CandStrongPw!123")
        assert client.post(
            "/api/jobs/live/refresh", headers={"Authorization": f"Bearer {cand_token}"}
        ).status_code == 403

        # Admin allowed up to 3 requests, then 429
        bootstrap_admin_user(
            db,
            email="p0_refresh_admin@example.com",
            password="AdminStrongPw!123",
            role="admin",
            must_change_password=False,
        )
        admin_token = _login(client, "p0_refresh_admin@example.com", "AdminStrongPw!123", admin=True)
        headers = {"Authorization": f"Bearer {admin_token}"}
        with patch("backend.app.routers.market.enqueue_market_ingest_job") as enqueue:
            enqueue.return_value.id = "queued"
            for _ in range(3):
                response = client.post("/api/jobs/live/refresh", headers=headers)
                assert response.status_code == 200
                assert response.json()["job_id"] == "queued"
            assert client.post("/api/jobs/live/refresh", headers=headers).status_code == 429
            assert enqueue.call_count == 3
    finally:
        for e in ("p0_cand@example.com", "p0_refresh_admin@example.com"):
            u = db.query(User).filter(User.email == e).first()
            if u:
                db.delete(u)
        db.commit()
        db.close()
        reset_rate_limits()


def test_pluggable_rate_limiter_factory(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_BACKEND", "memory")
    assert isinstance(get_rate_limiter(), InMemoryRateLimiter)
    monkeypatch.setattr(settings, "RATE_LIMIT_BACKEND", "redis")
    assert isinstance(get_rate_limiter(), ExternalRateLimiterStub)
    monkeypatch.setattr(settings, "RATE_LIMIT_BACKEND", "memory")


def test_health_telemetry_models_check(monkeypatch):
    monkeypatch.setattr(settings, "LLM_ENDPOINT", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "dummy-test-token")
    monkeypatch.setattr(settings, "LLM_MODEL", "qwen/qwen3.8-27b")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"data": [{"id": "qwen/qwen3.8-27b"}]}

    ht = HealthTelemetry()
    with patch("backend.app.services.health_telemetry.httpx.Client") as mock_client:
        mock_client.return_value.__enter__.return_value.get.return_value = mock_resp
        result = ht.check_llm_models_sync()
        assert result["llm_ok"] is True

    mock_resp.json.return_value = {"data": [{"id": "some-other-model"}]}
    with patch("backend.app.services.health_telemetry.httpx.Client") as mock_client:
        mock_client.return_value.__enter__.return_value.get.return_value = mock_resp
        result = ht.check_llm_models_sync()
        assert result["llm_ok"] is False

    ht.record_llm_call(used_fallback=False)
    ht.record_llm_call(used_fallback=True)
    snap = ht.snapshot()
    assert snap["fallback_counts"]["llm_calls_total"] == 2
    assert snap["fallback_counts"]["llm_fallbacks_total"] == 1
    assert snap["fallback_counts"]["llm_fallback_rate"] == 0.5
    assert "dummy-test-token" not in str(snap)


def test_config_accepts_local_environment():
    assert Settings(ENVIRONMENT="local").ENVIRONMENT == "local"
