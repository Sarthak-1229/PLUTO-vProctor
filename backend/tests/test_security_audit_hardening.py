"""Security audit & hardening regression tests for PLUTO vProctor."""
from __future__ import annotations

import uuid
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.core.errors import SECURITY_HEADERS
from backend.app.db.database import SessionLocal
from backend.app.db.models import User
from backend.app.main import app
from backend.app.services import catalyst_cloud_db, catalyst_context
from backend.app.services.answer_eval_service import answer_eval_service
from backend.app.services.llm_client import LLMClient
from backend.app.services.realtime.transport_adapter import P2PMediaTransportAdapter
from backend.app.services.security_service import create_access_token, hash_password

client = TestClient(app)


def _make_user(role: str = "candidate", password: str = "StrongPassword#2026"):
    uid = f"usr_sec_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@pluto.proctor"
    with SessionLocal() as db:
        u = User(
            id=uid,
            email=email,
            password_hash=hash_password(password),
            full_name=f"Security {role.title()}",
            role=role,
            is_active=True,
            email_verified=True,
            token_version=0,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        tok, _ = create_access_token(user_id=u.id, role=u.role, token_version=u.token_version)
        return u, {"Authorization": f"Bearer {tok}"}


def test_security_headers_present_and_hardened():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    for header in (
        "X-Content-Type-Options",
        "X-Frame-Options",
        "Referrer-Policy",
        "Permissions-Policy",
        "Cross-Origin-Opener-Policy",
        "Strict-Transport-Security",
        "Content-Security-Policy",
    ):
        assert header in SECURITY_HEADERS
        assert resp.headers.get(header) == SECURITY_HEADERS[header]


def test_stratus_test_sync_requires_admin_when_auth_enabled(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)

    anon = client.post("/api/stratus/test-sync")
    assert anon.status_code == 401

    _, cand_headers = _make_user(role="candidate")
    cand_resp = client.post("/api/stratus/test-sync", headers=cand_headers)
    assert cand_resp.status_code == 403

    _, admin_headers = _make_user(role="admin")
    admin_resp = client.post("/api/stratus/test-sync", headers=admin_headers)
    assert admin_resp.status_code == 200


def test_ready_endpoint_redacts_internal_telemetry_for_anonymous(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)

    anon_resp = client.get("/api/ready")
    assert anon_resp.status_code == 200
    anon_cat = anon_resp.json()["catalyst"]
    assert "cloud_db" not in anon_cat
    assert "stratus_db" not in anon_cat
    assert "stratus_bucket" not in anon_cat

    _, admin_headers = _make_user(role="admin")
    admin_resp = client.get("/api/ready", headers=admin_headers)
    assert admin_resp.status_code == 200
    admin_cat = admin_resp.json()["catalyst"]
    assert "cloud_db" in admin_cat
    assert "stratus_db" in admin_cat


def test_auth_login_omits_misleading_otp_sent_and_disables_demo_on_hosted(monkeypatch):
    cand, _ = _make_user(role="candidate", password="StrongPassword#2026")
    login_resp = client.post(
        "/api/auth/login",
        json={"email": cand.email, "password": "StrongPassword#2026"},
    )
    assert login_resp.status_code == 200
    assert "otp_sent" not in login_resp.json()

    monkeypatch.setenv("X_ZOHO_CATALYST_LISTEN_PORT", "9000")
    cfg_resp = client.get("/api/auth/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["demo_credentials_enabled"] is False


def test_catalyst_context_never_captures_user_cookie_or_authorization():
    catalyst_context.capture_catalyst_headers(
        {
            "x-zc-projectid": "73453000000046001",
            "x-zc-project-key": "k",
            "cookie": "session=secret",
            "authorization": "Bearer secret_jwt",
        }
    )
    with catalyst_context._HEADERS_LOCK:
        captured_keys = {k.lower() for k in catalyst_context._LAST_CATALYST_HEADERS.keys()}
    assert "x-zc-projectid" in captured_keys
    assert "cookie" not in captured_keys
    assert "authorization" not in captured_keys


def test_recording_upload_rejects_non_media_and_proctoring_bounds(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    cand, headers = _make_user(role="candidate")

    # Create a session owned by cand
    from backend.app.db.database import SessionLocal
    from backend.app.db.models import InterviewSession, Job
    import uuid

    sid = f"sess_sec_{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        job = db.query(Job).first()
        db.add(
            InterviewSession(
                id=sid,
                job_id=job.id,
                candidate_user_id=cand.id,
                candidate_name="Security Test Candidate",
                interview_mode="self_practice",
            )
        )
        db.commit()

    bad_rec = client.post(
        f"/api/interview/{sid}/recording",
        files={"file": ("evil.webm", b"<html><script>alert(1)</script></html>", "video/webm")},
        headers=headers,
    )
    assert bad_rec.status_code == 400

    bad_events = client.post(
        f"/api/interview/{sid}/proctoring-events",
        json={"events": [{"t_start": 1.0, "points_deducted": 99.0}]},
        headers=headers,
    )
    assert bad_events.status_code == 422


def test_webrtc_signal_validation_rejects_unknown_type():
    adapter = P2PMediaTransportAdapter()
    assert adapter.validate_signal_payload("offer", {"type": "offer", "sdp": "v=0"}) is True
    assert adapter.validate_signal_payload("arbitrary_evil_event", {"foo": "bar"}) is False
    assert adapter.validate_signal_payload("ice_candidate", {}) is False


def test_zcql_sanitization_and_llm_think_stripping():
    escaped = catalyst_cloud_db._sanitize_zcql_literal("a'b\\c\n\x00")
    assert escaped == "a''b\\\\c"

    client_llm = LLMClient()
    parsed = client_llm._extract_content_json(
        "<think>internal reasoning about rubric</think>\n```json\n{\"score\": 8}\n```",
        None,
    )
    assert parsed == {"score": 8}


def test_answer_eval_algorithmic_cloud_fallback_without_sentence_transformer(monkeypatch):
    monkeypatch.setattr(answer_eval_service, "_get_st_model", lambda: None)
    answer_eval_service._ensure_components_loaded()
    res = answer_eval_service.evaluate_answer_algorithmic(
        question="What is a Canary Deployment?",
        reference_answer="New versions are released to a small subset of users first to validate performance before a full rollout.",
        expected_keywords=["canary", "users", "performance", "rollout", "validation"],
        candidate_transcript="Canary deployment is releasing software to a small group of users to test performance before rolling out to everyone.",
    )
    assert res["embedding_similarity"] >= 0.5
    assert res["algorithmic_score"] >= 70.0

    off_topic = answer_eval_service.evaluate_answer_algorithmic(
        question="What is a Canary Deployment?",
        reference_answer="New versions are released to a small subset of users first to validate performance before a full rollout.",
        expected_keywords=["canary", "users", "performance", "rollout", "validation"],
        candidate_transcript="I really enjoy baking chocolate chip cookies on sunny Sunday afternoons.",
    )
    assert off_topic["algorithmic_score"] <= 15.0


def test_runtime_safety_guards_staging_environment():
    import pytest
    from backend.app.config import Settings

    with pytest.raises(RuntimeError, match="COOKIE_SECURE must be True in staging"):
        Settings(
            ENVIRONMENT="staging",
            AUTH_ENABLED=True,
            SECRET_KEY="a" * 40,
            COOKIE_SECURE=False,
        ).validate_runtime_safety()
