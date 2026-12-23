"""Tests for Plan A: IST daily interview cap, Deepgram budget guard, ASR failover order,
audio trimming timestamp remap, follow-up timeout fallback, and LLM concurrency limit."""
from __future__ import annotations

import asyncio
import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import numpy as np
import pytest
from scipy.io import wavfile
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.config import settings
from backend.app.core.errors import AppError
from backend.app.db.database import Base
from backend.app.db.models import ASRUsageLog, InterviewSession, Job, User
from backend.app.pipelines.asr import Segment, TranscriptionResult, Word, WordSource
from backend.app.pipelines.asr import registry as asr_registry
from backend.app.pipelines.audio_pipeline import AudioAnalysisPipeline
from backend.app.services.asr_budget import (
    estimate_asr_cost_usd,
    get_deepgram_budget_snapshot,
    is_deepgram_budget_exhausted,
    record_asr_usage,
)
from backend.app.services.interview_cap import (
    enforce_daily_interview_cap,
    get_ist_day_bounds_utc_naive,
    is_user_exempt_from_daily_cap,
)
from backend.app.services.interview_service import interview_service


@pytest.fixture()
def isolated_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _make_user(db, uid: str, email: str, role: str = "candidate") -> User:
    u = User(
        id=uid,
        email=email,
        full_name=uid,
        password_hash="hashed",
        role=role,
        is_active=True,
    )
    db.add(u)
    db.commit()
    return u


def _make_job(db) -> Job:
    j = Job(id="job_test_cap", title="Test Role", company="TestCo")
    db.add(j)
    db.commit()
    return j


def test_daily_cap_exemptions_and_ist_midnight_reset(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "MAX_INTERVIEWS_PER_USER_PER_DAY", 2)
    monkeypatch.setattr(settings, "DAILY_INTERVIEW_CAP_ALLOWLIST", "vip@example.com,usr_vip")

    _make_job(isolated_db)
    cand = _make_user(isolated_db, "usr_cand", "cand@example.com", "candidate")
    admin = _make_user(isolated_db, "usr_adm", "adm@example.com", "admin")
    sadmin = _make_user(isolated_db, "usr_sadm", "sadm@example.com", "super_admin")
    vip = _make_user(isolated_db, "usr_vip2", "vip@example.com", "candidate")

    assert is_user_exempt_from_daily_cap(admin) is True
    assert is_user_exempt_from_daily_cap(sadmin) is True
    assert is_user_exempt_from_daily_cap(vip) is True
    assert is_user_exempt_from_daily_cap(cand) is False

    # 2026-12-21 18:29:00 UTC == 2026-12-21 23:59:00 IST
    before_midnight_utc = datetime.datetime(2026, 12, 21, 18, 29, 0)
    # 2026-12-21 18:31:00 UTC == 2026-12-22 00:01:00 IST
    after_midnight_utc = datetime.datetime(2026, 12, 21, 18, 31, 0)

    start_before, _ = get_ist_day_bounds_utc_naive(before_midnight_utc)
    start_after, _ = get_ist_day_bounds_utc_naive(after_midnight_utc)
    assert start_after - start_before == datetime.timedelta(days=1)

    for i in range(2):
        isolated_db.add(
            InterviewSession(
                id=f"sess_cap_{i}",
                job_id="job_test_cap",
                candidate_user_id=cand.id,
                candidate_name="Cand",
                created_at=before_midnight_utc - datetime.timedelta(minutes=5 + i),
            )
        )
    isolated_db.commit()

    # At 23:59 IST -> blocked with readable 429 message mentioning IST reset
    with pytest.raises(AppError) as exc_info:
        enforce_daily_interview_cap(isolated_db, cand, now_utc=before_midnight_utc)
    assert exc_info.value.status_code == 429
    assert exc_info.value.code == "daily_interview_limit_reached"
    assert "12:00 AM IST" in str(exc_info.value.detail)

    # At 00:01 IST -> counter reset, allowed!
    enforce_daily_interview_cap(isolated_db, cand, now_utc=after_midnight_utc)

    # Exempt users never blocked even at 23:59 IST
    for i in range(3):
        isolated_db.add(
            InterviewSession(
                id=f"sess_adm_{i}",
                job_id="job_test_cap",
                candidate_user_id=admin.id,
                candidate_name="Admin",
                created_at=before_midnight_utc - datetime.timedelta(minutes=1 + i),
            )
        )
    isolated_db.commit()
    enforce_daily_interview_cap(isolated_db, admin, now_utc=before_midnight_utc)


def test_deepgram_budget_alerts_and_exhaustion(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "DEEPGRAM_BUDGET_USD", 10.0)
    monkeypatch.setattr(settings, "DEEPGRAM_PRICE_PER_MIN", 0.01)  # $0.01/min => 1000 min = $10
    monkeypatch.setattr(settings, "DEEPGRAM_WARN_PCT_1", 50.0)
    monkeypatch.setattr(settings, "DEEPGRAM_WARN_PCT_2", 80.0)

    # Below 50%
    record_asr_usage(isolated_db, provider="deepgram", audio_seconds=60 * 300)  # $3.00 (30%)
    snap = get_deepgram_budget_snapshot(isolated_db)
    assert snap["warn_50"] is False and snap["warn_80"] is False and snap["exhausted"] is False
    assert snap["alerts"] == []

    # Hit 55%
    record_asr_usage(isolated_db, provider="deepgram", audio_seconds=60 * 250)  # +$2.50 => $5.50
    snap = get_deepgram_budget_snapshot(isolated_db)
    assert snap["warn_50"] is True and snap["warn_80"] is False and snap["exhausted"] is False
    assert any("50%" in a for a in snap["alerts"])

    # Hit 85%
    record_asr_usage(isolated_db, provider="deepgram", audio_seconds=60 * 300)  # +$3.00 => $8.50
    snap = get_deepgram_budget_snapshot(isolated_db)
    assert snap["warn_50"] is True and snap["warn_80"] is True and snap["exhausted"] is False
    assert any("80%" in a for a in snap["alerts"])

    # Hit 100%
    record_asr_usage(isolated_db, provider="deepgram", audio_seconds=60 * 150)  # +$1.50 => $10.00
    snap = get_deepgram_budget_snapshot(isolated_db)
    assert snap["exhausted"] is True
    assert is_deepgram_budget_exhausted(isolated_db) is True
    assert any("faster_whisper" in a for a in snap["alerts"])


def test_deepgram_fail_closed_and_account_for_pending_usage(isolated_db, monkeypatch):
    from backend.app.services.asr_budget import reserve_deepgram
    monkeypatch.setattr(settings, "DEEPGRAM_BUDGET_USD", 1.0)
    monkeypatch.setattr(settings, "DEEPGRAM_PRICE_PER_MIN", 1.0)
    assert is_deepgram_budget_exhausted(None)
    assert reserve_deepgram(isolated_db, 40, None)
    assert reserve_deepgram(isolated_db, 21, None) is None
    assert reserve_deepgram(isolated_db, 20, None)
    assert get_deepgram_budget_snapshot(isolated_db)["exhausted"]
    with patch.object(isolated_db, "query", side_effect=RuntimeError("unavailable")):
        assert is_deepgram_budget_exhausted(isolated_db)


def test_asr_provider_order_and_gates(isolated_db, monkeypatch):
    asr_registry.clear_asr_provider_cache()
    monkeypatch.setattr(settings, "ASR_PROVIDER", "auto")
    monkeypatch.setattr(settings, "ASR_PROVIDER_ORDER", "deepgram,groq,zoho_quickml,faster_whisper")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "fixture")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "fixture")
    monkeypatch.setattr(settings, "GROQ_WHISPER_ENABLED", False)
    monkeypatch.setattr(settings, "QML_PROJECT_ID", "proj")
    monkeypatch.setattr(settings, "QML_ORG_ID", "org")
    monkeypatch.setattr(settings, "QML_STT_ACCESS_TOKEN", "tok")

    # English: Groq gated OFF, Zoho QuickML skipped for English
    chain_en = [p.name for p in asr_registry.get_asr_provider_chain(language="en", db=isolated_db)]
    assert chain_en == ["deepgram", "faster_whisper"]

    # Non-English: Zoho QuickML allowed (Groq still OFF)
    chain_hi = [p.name for p in asr_registry.get_asr_provider_chain(language="hi", db=isolated_db)]
    assert chain_hi == ["deepgram", "zoho_quickml", "faster_whisper"]

    # Exhaust Deepgram budget -> auto-skip Deepgram straight to faster_whisper
    monkeypatch.setattr(settings, "DEEPGRAM_BUDGET_USD", 1.0)
    monkeypatch.setattr(settings, "DEEPGRAM_PRICE_PER_MIN", 1.0)
    record_asr_usage(isolated_db, provider="deepgram", audio_seconds=60.0)
    chain_exhausted = [p.name for p in asr_registry.get_asr_provider_chain(language="en", db=isolated_db)]
    assert chain_exhausted == ["faster_whisper"]
    asr_registry.clear_asr_provider_cache()


@pytest.mark.parametrize("status_code", [401, 402, 429])
def test_asr_failover_on_http_errors(isolated_db, monkeypatch, tmp_path, status_code):
    asr_registry.clear_asr_provider_cache()
    monkeypatch.setattr(settings, "ASR_PROVIDER", "auto")
    monkeypatch.setattr(settings, "ASR_PROVIDER_ORDER", "deepgram,faster_whisper")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "fixture")
    monkeypatch.setattr(settings, "DEEPGRAM_BUDGET_USD", 200.0)

    dummy_wav = tmp_path / "sample.wav"
    wavfile.write(str(dummy_wav), 16000, np.zeros(16000, dtype=np.int16))

    failing_dg = MagicMock()
    failing_dg.name = "deepgram"
    req = httpx.Request("POST", "https://api.deepgram.com/v1/listen")
    resp = httpx.Response(status_code, request=req)
    failing_dg.transcribe.side_effect = httpx.HTTPStatusError(f"HTTP {status_code}", request=req, response=resp)

    ok_fw = MagicMock()
    ok_fw.name = "faster_whisper"
    ok_fw.transcribe.return_value = TranscriptionResult(
        segments=[Segment(text="hello world", start=0.0, end=1.0, words=[], avg_logprob=0.0, no_speech_prob=0.0)],
        full_text="hello world",
        words=[Word(text="hello", start=0.0, end=0.5, confidence=0.95, source=WordSource.ASR)],
        duration_sec=1.0,
        provider_name="faster_whisper",
    )

    with patch.object(asr_registry, "get_asr_provider_chain", return_value=[failing_dg, ok_fw]):
        res = asr_registry.transcribe_with_fallback(dummy_wav, session_id="sess_fo", db=isolated_db)

    assert res.provider_name == "faster_whisper"
    assert res.full_text == "hello world"
    rows = isolated_db.query(ASRUsageLog).order_by(ASRUsageLog.created_at.asc()).all()
    assert len(rows) == 2
    assert rows[0].provider == "deepgram" and rows[0].status == "fallback" and rows[0].estimated_cost_usd == 0.0
    assert rows[1].provider == "faster_whisper" and rows[1].status == "ok"


def test_audio_trim_drops_tts_and_silence_and_remaps_timestamps(tmp_path):
    sr = 16000
    t = np.linspace(0, 1.0, sr, endpoint=False)
    tone = (np.sin(2 * np.pi * 440 * t) * 12000).astype(np.int16)
    silence_2s = np.zeros(sr * 2, dtype=np.int16)
    # Timeline: [0-1s tone/TTS] [1-3s silence] [3-4s candidate speech]
    pcm = np.concatenate([tone, silence_2s, tone])
    raw_wav = tmp_path / "raw.wav"
    out_wav = tmp_path / "trimmed.wav"
    wavfile.write(str(raw_wav), sr, pcm)

    _, time_map = AudioAnalysisPipeline.trim_wav_for_asr(
        raw_wav,
        out_wav,
        tts_windows=[(0.0, 1.0)],
        min_silence_sec=0.8,
    )
    _, trimmed_pcm = wavfile.read(str(out_wav))
    # Original 4.0s should be trimmed drastically (< 2.0s)
    assert len(trimmed_pcm) / float(sr) < 2.0
    assert len(time_map) >= 1
    # Speech starts near 3.0s in original recording; remapping a trimmed speech point should land in [2.9, 4.0]
    mapped = AudioAnalysisPipeline.remap_trimmed_time(len(trimmed_pcm) / float(sr) - 0.5, time_map)
    assert 2.8 <= mapped <= 4.0


@pytest.mark.parametrize("mode", ["timeout", "invented", "empty"])
def test_followup_uses_only_unused_spoken_dataset_rows(isolated_db, monkeypatch, mode):
    from backend.app.services.interview_service import FollowUpResponse
    from backend.app.db.models import Question, SessionQuestion
    for ident, split, spoken in [("q_fu_2", "val", True), ("eval", "test", True), ("written", "train", False)]:
        isolated_db.add(Question(id=ident, split=split, spoken_ok=spoken, question="How does a B-tree work?", answer="Balanced nodes."))

    monkeypatch.setattr(settings, "FOLLOWUP_LLM_TIMEOUT_SEC", 0.2)
    _make_job(isolated_db)
    sess = InterviewSession(
        id="sess_fu_timeout",
        job_id="job_test_cap",
        candidate_name="Test",
    )
    isolated_db.add(sess)
    isolated_db.commit()

    async def slow_generate_json(**kwargs):
        if mode == "timeout":
            await asyncio.sleep(2.0)
        return FollowUpResponse(has_follow_up=True, follow_up_question="Invented wording")

    fake_q = {
        "id": "q_fu_1",
        "question": "Explain database indexing.",
        "answer": "Indexes speed up reads using B-trees at the cost of write overhead.",
        "domain": "Databases",
        "expected_keywords": ["b-tree", "write overhead"],
    }

    neighbors = [{"id": ident, "question": "Wrong text", "answer": ""} for ident in ["eval", "written", "q_fu_1"]]
    if mode != "empty":
        neighbors.append({"id": "q_fu_2", "question": "Wrong text", "answer": ""})
    with (
        patch.dict("backend.app.services.question_service.question_service.questions_by_id", {"q_fu_1": fake_q}),
        patch("backend.app.services.interview_service.question_service.find_nearest_neighbors", return_value=neighbors),
        patch("backend.app.services.interview_service.llm_client.generate_json", side_effect=slow_generate_json),
    ):
        res = asyncio.run(
            interview_service.generate_rag_followup(
                session_id="sess_fu_timeout",
                current_question_id="q_fu_1",
                transcript="Indexes help make SQL queries faster when searching tables.",
                db=isolated_db,
            )
        )

    if mode == "empty":
        assert res is None
        return
    assert res["follow_up_question"] == "How does a B-tree work?"
    row = isolated_db.query(SessionQuestion).one()
    assert row.question_id == "q_fu_2"
    assert row.order_index == res["order_index"]


def test_default_llm_concurrency_is_free_tier_safe():
    from backend.app.config import Settings

    assert Settings.model_fields["LLM_MAX_CONCURRENCY"].default == 1
    assert Settings.model_fields["GROQ_WHISPER_ENABLED"].default is False
    assert Settings.model_fields["ASR_PROVIDER_ORDER"].default == "deepgram,faster_whisper"
    assert estimate_asr_cost_usd("deepgram", 60.0) == pytest.approx(0.0043)
    assert estimate_asr_cost_usd("faster_whisper", 600.0) == 0.0
