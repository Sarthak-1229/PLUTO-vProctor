"""Tests for P4 LLM/ASR resilience: cloud bypass, semaphore, Retry-After, circuit breaker, BE-4, FE-7 & daily cap."""
from __future__ import annotations

import asyncio
import datetime
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.db.database import SessionLocal
from backend.app.db.models import InterviewReport, InterviewSession, Job, SessionQuestion, User
from backend.app.main import app
from backend.app.services.answer_eval_service import AnswerEvaluationService, LLMRubricResponse
from backend.app.services.health_telemetry import HealthTelemetry
from backend.app.services.llm_client import CircuitBreaker, LLMClient
from backend.app.services.report_service import ReportService
from backend.app.services.resume_profile_service import create_interview_session_from_saved_resume


def test_cloud_diagnostics_and_generation_keep_provider_credentials_paired(monkeypatch):
    monkeypatch.setattr(settings, "LLM_ENDPOINT", "https://primary.invalid/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    monkeypatch.setattr(settings, "QUICKML_ENDPOINT", "https://secondary.invalid/v1")
    monkeypatch.setattr(settings, "QUICKML_API_KEY", "fixture")
    monkeypatch.setattr(settings, "QUICKML_MODEL", "secondary")
    monkeypatch.setattr(settings, "LLM_MODEL", "primary")
    endpoint, _, model = LLMClient._resolve_cloud_llm_config()
    assert endpoint == "https://secondary.invalid/v1/chat/completions"
    assert model == "secondary"
    with patch("backend.app.services.health_telemetry.httpx.Client") as client:
        get = client.return_value.__enter__.return_value.get
        get.return_value.status_code = 401
        HealthTelemetry().check_llm_models_sync()
        assert get.call_args.args[0] == "https://secondary.invalid/v1/models"
    monkeypatch.setattr(settings, "LLM_API_KEY", "first")
    assert LLMClient._resolve_cloud_llm_config()[2] == "primary"


def test_secondary_generation_records_failover(monkeypatch):
    from backend.app.services.health_telemetry import health_telemetry
    monkeypatch.setattr(settings, "LLM_ENDPOINT", "https://primary.invalid/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "first")
    monkeypatch.setattr(settings, "LLM_CLOUD_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(settings, "QUICKML_ENDPOINT", "https://secondary.invalid/v1")
    monkeypatch.setattr(settings, "QUICKML_API_KEY", "second")
    monkeypatch.setattr(settings, "QUICKML_MODEL", "secondary")
    before = health_telemetry.llm_fallbacks_total
    response = MagicMock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": '{"ok": true}'}}]}
    with patch("backend.app.services.llm_client.httpx.AsyncClient") as client:
        post = client.return_value.__aenter__.return_value.post
        post.side_effect = [MagicMock(status_code=429), response]
        result = asyncio.run(LLMClient().generate_json("sys", "usr"))
        assert result == {"ok": True}
        assert post.call_args.kwargs["json"]["model"] == "secondary"
    assert health_telemetry.llm_fallbacks_total == before + 1


def test_cloud_mode_bypasses_ollama_on_failure(monkeypatch):
    """P-4: when cloud LLM is configured, failures MUST NOT fall through to local Ollama."""
    monkeypatch.setattr(settings, "LLM_ENDPOINT", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-cloud-key")
    monkeypatch.setattr(settings, "LLM_CLOUD_MAX_ATTEMPTS", 1)

    client = LLMClient()
    called_urls = []

    class _FakeResp:
        status_code = 500
        headers = {}

        def json(self):
            return {"error": "server error"}

    class _FakeAsyncClient:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, url, **_kw):
            called_urls.append(url)
            return _FakeResp()

    with patch("backend.app.services.llm_client.httpx.AsyncClient", _FakeAsyncClient):
        out = asyncio.run(
            client.generate_json("sys", "usr", fallback_factory=lambda: {"fallback": True})
        )
    assert out == {"fallback": True}
    assert len(called_urls) == 1
    assert "api.groq.com" in called_urls[0]
    assert not any("11434" in u or "api/chat" in u for u in called_urls)


def test_retry_after_honored_and_succeeds_on_second_attempt(monkeypatch):
    monkeypatch.setattr(settings, "LLM_ENDPOINT", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-cloud-key")
    monkeypatch.setattr(settings, "LLM_CLOUD_MAX_ATTEMPTS", 3)

    client = LLMClient()
    attempts = {"n": 0}
    sleeps = []

    class _Resp429:
        status_code = 429
        headers = {"Retry-After": "1.2"}

        def json(self):
            return {}

    class _Resp200:
        status_code = 200
        headers = {}

        def json(self):
            return {"choices": [{"message": {"content": '{"relevance":8,"clarity":9,"depth":7,"one_line_feedback":"Good"}'}}]}

    class _FakeAsyncClient:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, _url, **_kw):
            attempts["n"] += 1
            return _Resp429() if attempts["n"] == 1 else _Resp200()

    async def _fake_sleep(sec):
        sleeps.append(sec)

    with patch("backend.app.services.llm_client.httpx.AsyncClient", _FakeAsyncClient), patch(
        "backend.app.services.llm_client.asyncio.sleep", _fake_sleep
    ):
        res = asyncio.run(client.generate_json("sys", "usr", response_model=LLMRubricResponse))

    assert res is not None and res.relevance == 8
    assert attempts["n"] == 2
    assert sleeps and abs(sleeps[0] - 1.2) < 0.01


def test_semaphore_bounds_concurrent_cloud_calls(monkeypatch):
    monkeypatch.setattr(settings, "LLM_ENDPOINT", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-cloud-key")
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENCY", 2)
    monkeypatch.setattr(settings, "LLM_CLOUD_MAX_ATTEMPTS", 1)

    client = LLMClient()
    tracker = {"active": 0, "peak": 0}

    class _Resp200:
        status_code = 200
        headers = {}

        def json(self):
            return {"choices": [{"message": {"content": '{"ok": true}'}}]}

    class _FakeAsyncClient:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, _url, **_kw):
            tracker["active"] += 1
            tracker["peak"] = max(tracker["peak"], tracker["active"])
            await asyncio.sleep(0.05)
            tracker["active"] -= 1
            return _Resp200()

    async def _run_six():
        await asyncio.gather(*[client.generate_json("sys", "usr") for _ in range(6)])

    with patch("backend.app.services.llm_client.httpx.AsyncClient", _FakeAsyncClient):
        asyncio.run(_run_six())
    assert tracker["peak"] <= 2


def test_circuit_breaker_opens_and_recovers():
    cb = CircuitBreaker(failure_threshold=3, window_seconds=60, cooldown_seconds=1)
    assert cb.state == "closed"
    for _ in range(3):
        assert cb.allow_request() is True
        cb.record_failure()
    assert cb.state == "open"
    assert cb.allow_request() is False

    # Wait past cooldown -> half_open -> success closes
    with patch("backend.app.services.llm_client.time.monotonic", return_value=1e9):
        assert cb.state == "half_open"
        assert cb.allow_request() is True
        cb.record_success()
    assert cb.state == "closed"


def test_be4_bm25_scores_against_actual_reference_answer():
    svc = AnswerEvaluationService()
    s_match = svc._score_bm25_against_reference(
        "btree indexes speed up sql lookups",
        "B-tree indexes dramatically speed up SQL range and equality lookups.",
    )
    s_unrelated = svc._score_bm25_against_reference(
        "btree indexes speed up sql lookups",
        "Photosynthesis converts sunlight into chemical energy inside chloroplasts.",
    )
    assert s_match > s_unrelated


def test_fe7_scoring_mode_and_asr_provider_in_report_and_pdf():
    db = SessionLocal()
    job = db.query(Job).first()
    sid = f"sess_p4_rep_{uuid.uuid4().hex[:8]}"
    try:
        db.add(
            InterviewSession(
                id=sid,
                job_id=job.id,
                candidate_name="P4 Rep Candidate",
                interview_status="ANALYZED",
                screening_details={"asr_provider": "deepgram", "matched_required_skills": []},
            )
        )
        db.add(
            SessionQuestion(
                session_id=sid,
                order_index=0,
                custom_question_text="What is ACID?",
                transcript="Atomicity Consistency Isolation Durability protect database transactions.",
                start_time_sec=0.0,
                end_time_sec=20.0,
                answer_score={
                    "overall_answer_score": 78.0,
                    "algorithmic_score": 78.0,
                    "llm_score": 78.0,
                    "scoring_mode": "fallback",
                    "matched_keywords": ["ACID"],
                    "missed_keywords": [],
                    "rubric_breakdown": {"technical_accuracy": 78.0, "technical_depth": 75.0, "communication_clarity": 80.0},
                },
            )
        )
        db.commit()

        rep_svc = ReportService()
        with patch("backend.app.services.report_service.llm_client.generate_json", new=AsyncMock(return_value=None)):
            report = asyncio.run(rep_svc.generate_report(sid, db))
        assert report["scoring_mode"] == "fallback"
        assert report["asr_provider"] == "deepgram"
        assert report["scoring_mode_note"]

        pdf_bytes = rep_svc.generate_pdf_report(report)
        assert pdf_bytes.startswith(b"%PDF")
        assert len(pdf_bytes) > 1000
    finally:
        db.query(InterviewReport).filter(InterviewReport.session_id == sid).delete()
        db.query(SessionQuestion).filter(SessionQuestion.session_id == sid).delete()
        s = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
        if s:
            db.delete(s)
        db.commit()
        db.close()


def test_ready_returns_503_when_require_llm_ready_and_llm_down(monkeypatch):
    from backend.app.services.health_telemetry import health_telemetry

    monkeypatch.setattr(settings, "REQUIRE_LLM_READY", True)
    monkeypatch.setattr(health_telemetry, "llm_ok", False)
    client = TestClient(app)
    res = client.get("/api/ready")
    assert res.status_code == 503
    assert res.json()["status"] == "degraded"
    assert res.json()["llm_ok"] is False


def test_health_telemetry_1h_fallback_rate():
    ht = HealthTelemetry()
    ht.record_llm_call(used_fallback=False)
    ht.record_llm_call(used_fallback=True)
    snap = ht.snapshot()
    assert snap["fallback_rate_last_1h"] == 0.5
    assert snap["fallback_counts"]["llm_calls_last_1h"] == 2
    assert snap["fallback_counts"]["llm_fallbacks_last_1h"] == 1


def test_daily_per_user_interview_cap_returns_429(monkeypatch):
    monkeypatch.setattr(settings, "MAX_INTERVIEWS_PER_USER_PER_DAY", 2)
    db = SessionLocal()
    job = db.query(Job).first()
    email = f"p4_cap_{uuid.uuid4().hex[:6]}@example.com"
    client = TestClient(app)
    try:
        reg = client.post("/api/auth/register", json={"email": email, "password": "CapStrongPw!123", "full_name": "Cap User"})
        assert reg.status_code == 201
        tok = reg.json()["access_token"]
        user = db.query(User).filter(User.email == email).first()

        # Pre-insert 2 sessions within last 24 h
        for i in range(2):
            db.add(
                InterviewSession(
                    id=f"sess_cap_{uuid.uuid4().hex[:8]}",
                    job_id=job.id,
                    candidate_user_id=user.id,
                    candidate_name="Cap User",
                    interview_status="CREATED",
                )
            )
        db.commit()

        res = client.post(
            "/api/resume/upload",
            headers={"Authorization": f"Bearer {tok}"},
            data={"job_id": "cybersecurity-analyst"},
            files={"file": ("cv.txt", b"Python developer with FastAPI SQL Docker experience. Education: BTech. Projects: API.", "text/plain")},
        )
        assert res.status_code == 429
        assert res.json()["error"]["code"] == "daily_interview_limit_reached"
    finally:
        u = db.query(User).filter(User.email == email).first()
        if u:
            db.query(InterviewSession).filter(InterviewSession.candidate_user_id == u.id).delete()
            db.delete(u)
            db.commit()
        db.close()
