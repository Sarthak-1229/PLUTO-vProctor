"""Tests for P3 durable processing queue, worker heartbeat, idempotency, BE-2, and worker isolation."""
from __future__ import annotations

import asyncio
import datetime
import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from backend.app.config import settings
from backend.app.db.database import SessionLocal
from backend.app.db.models import (
    InterviewReport,
    InterviewSession,
    Job,
    ProcessingJob,
    ProctoringEvent,
    SessionQuestion,
    User,
    WorkerHeartbeat,
)
from backend.app.main import app
from backend.app.services.admin_bootstrap import bootstrap_admin_user
from backend.app.services.analysis_service import analysis_service
from backend.app.services.durable_job_queue import (
    build_status_payload,
    claim_next_job,
    complete_job,
    enqueue_job,
    fail_job,
    get_queue_and_worker_health,
    reconcile_stuck_jobs,
    record_heartbeat,
)
from backend.app.services.worker_auth import mint_worker_token


def _make_session(db, *, status: str = "RECORDED") -> str:
    job = db.query(Job).first()
    assert job is not None
    sid = f"sess_p3_{uuid.uuid4().hex[:10]}"
    db.add(
        InterviewSession(
            id=sid,
            job_id=job.id,
            candidate_name="P3 Candidate",
            interview_status=status,
            video_filename=f"{sid}_interview.webm",
        )
    )
    db.commit()
    return sid


def _cleanup_session(db, sid: str) -> None:
    db.query(ProcessingJob).filter(ProcessingJob.session_id == sid).delete()
    db.query(ProctoringEvent).filter(ProctoringEvent.session_id == sid).delete()
    db.query(InterviewReport).filter(InterviewReport.session_id == sid).delete()
    db.query(SessionQuestion).filter(SessionQuestion.session_id == sid).delete()
    s = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
    if s:
        db.delete(s)
    db.commit()


def test_partial_unique_active_job_index_and_idempotent_enqueue():
    """Amendment 2: DB enforces one active job per session; enqueue_job handles conflict idempotently."""
    db = SessionLocal()
    sid = _make_session(db)
    try:
        j1 = enqueue_job(db, sid)
        j2 = enqueue_job(db, sid)
        assert j1.id == j2.id

        # Raw duplicate active INSERT must fail at DB constraint level
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        db.add(
            ProcessingJob(
                id=f"pjob_dup_{uuid.uuid4().hex[:8]}",
                session_id=sid,
                status="QUEUED",
                run_after=now,
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # After completion, a new job for the same session IS allowed
        complete_job(db, j1.id, duration_seconds=12.5)
        j3 = enqueue_job(db, sid)
        assert j3.id != j1.id
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_concurrent_workers_never_double_claim():
    db = SessionLocal()
    sid = _make_session(db)
    try:
        # Clear unrelated queued/retrying rows left by earlier tests in shared SQLite test DB
        db.query(ProcessingJob).filter(ProcessingJob.status.in_(("QUEUED", "RETRYING"))).delete(synchronize_session=False)
        db.commit()

        job = enqueue_job(db, sid)

        def _claim(wid: str):
            with SessionLocal() as wdb:
                res = claim_next_job(wdb, wid)
                return res.id if res else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(_claim, ["wrk-a", "wrk-b"]))

        claimed = [r for r in results if r is not None]
        assert claimed == [job.id]
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_reconciler_recovers_stale_lock_and_untracked_recorded_session():
    db = SessionLocal()
    sid_stale = _make_session(db, status="RECORDED")
    sid_orphan = _make_session(db, status="RECORDED")
    try:
        j = enqueue_job(db, sid_stale)
        claimed = claim_next_job(db, "dead-worker")
        assert claimed is not None and claimed.id == j.id
        claimed.locked_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(minutes=30)
        db.commit()

        summary = reconcile_stuck_jobs(db, lock_timeout_sec=1200)
        assert summary["released_stale"] >= 1
        assert summary["enqueued_recorded"] >= 1

        db.refresh(claimed)
        assert claimed.status == "RETRYING"
        assert claimed.locked_by is None
        orphan_job = db.query(ProcessingJob).filter(ProcessingJob.session_id == sid_orphan).first()
        assert orphan_job is not None and orphan_job.status == "QUEUED"
    finally:
        _cleanup_session(db, sid_stale)
        _cleanup_session(db, sid_orphan)
        db.close()


def test_fail_backoff_dead_letter_and_retry_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "PROCESSING_MODE", "worker")
    monkeypatch.setattr(settings, "WORKER_HEARTBEAT_TIMEOUT_SEC", 120)
    db = SessionLocal()
    sid = _make_session(db, status="RECORDED")
    try:
        j = enqueue_job(db, sid, max_attempts=2)
        claim_next_job(db, "w1")
        j = fail_job(db, j.id, "boom 1")
        assert j.status == "RETRYING"

        # Fast-forward run_after to test final attempt -> FAILED
        j.run_after = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(seconds=5)
        db.commit()
        claim_next_job(db, "w1")
        j = fail_job(db, j.id, "boom 2")
        assert j.status == "FAILED"

        client = TestClient(app)
        retry_res = client.post(f"/api/analysis/{sid}/retry")
        assert retry_res.status_code == 202
        db.refresh(j)
        assert j.status == "QUEUED"
        assert j.attempts == 0
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_idempotent_analysis_halfway_failure_and_retry():
    """Amendment 3: halfway failure rolls back cleanly; retry produces zero duplicate events & identical score."""
    db = SessionLocal()
    sid = _make_session(db, status="RECORDED")
    try:
        # Stub recording file so pipeline executes real DB transaction path
        rec = settings.STORAGE_DIR / "recordings" / f"{sid}_interview.webm"
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_bytes(b"\x1a\x45\xdf\xa3" + b"0" * 512)

        # Pre-seed one client integrity event (must be preserved)
        db.add(
            ProctoringEvent(
                session_id=sid,
                t_start=5.0,
                t_end=6.0,
                category="Integrity",
                type="TAB_BLUR",
                severity="HIGH",
                points_deducted=5.0,
                reason="Client tab blur",
            )
        )
        db.add(
            SessionQuestion(
                session_id=sid,
                order_index=0,
                custom_question_text="Explain indexing in SQL.",
                transcript="Indexes speed up reads using B-tree lookups.",
                start_time_sec=0.0,
                end_time_sec=20.0,
            )
        )
        db.commit()

        fake_video = {"events": [{"t_start": 2.0, "t_end": 4.0, "category": "Eye Contact", "type": "LOOK_AWAY", "severity": "LOW", "points_deducted": 1.0, "reason": "Looked away"}], "metrics": {"look_away_count": 1}}
        fake_audio = {"events": [], "metrics": {"wpm": 120}, "transcript": "Indexes speed up reads using B-tree lookups.", "words": []}

        class _FakeVP:
            def analyze_video(self, *_a, **_kw):
                return fake_video

        class _FakeAP:
            def analyze_audio(self, *_a, **_kw):
                return fake_audio

        with patch.object(analysis_service, "_video_pipeline", _FakeVP()), patch.object(
            analysis_service, "_audio_pipeline", _FakeAP()
        ), patch(
            "backend.app.services.answer_eval_service.answer_eval_service.evaluate_answer",
            new=AsyncMock(side_effect=RuntimeError("simulated halfway crash")),
        ):
            with pytest.raises(RuntimeError, match="halfway crash"):
                asyncio.run(analysis_service.run_analysis(sid))

        # Transaction rolled back: NO partial server LOOK_AWAY event persisted; client TAB_BLUR intact!
        ev_after_fail = db.query(ProctoringEvent).filter(ProctoringEvent.session_id == sid).all()
        assert [e.type for e in ev_after_fail] == ["TAB_BLUR"]

        fixed_score = {"final_score": 82.5, "algorithmic_score": 82.5}
        with patch.object(analysis_service, "_video_pipeline", _FakeVP()), patch.object(
            analysis_service, "_audio_pipeline", _FakeAP()
        ), patch(
            "backend.app.services.answer_eval_service.answer_eval_service.evaluate_answer",
            new=AsyncMock(return_value=fixed_score),
        ):
            asyncio.run(analysis_service.run_analysis(sid))
            # Run a second time (retry simulation) -> ZERO duplicates & identical score
            asyncio.run(analysis_service.run_analysis(sid))

        db.expire_all()
        ev_final = db.query(ProctoringEvent).filter(ProctoringEvent.session_id == sid).all()
        assert sorted(e.type for e in ev_final) == ["LOOK_AWAY", "TAB_BLUR"]
        sq = db.query(SessionQuestion).filter(SessionQuestion.session_id == sid).first()
        assert sq.answer_score == fixed_score
        rec.unlink(missing_ok=True)
    finally:
        _cleanup_session(db, sid)
        db.close()


def test_delayed_status_heartbeat_and_admin_health_metrics(monkeypatch):
    """Amendments 4, 5, 8: missing heartbeat triggers 'delayed' state & admin health alert/metrics."""
    monkeypatch.setattr(settings, "PROCESSING_MODE", "worker")
    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    db = SessionLocal()
    sid = _make_session(db, status="RECORDED")
    admin_email = f"p3_adm_{uuid.uuid4().hex[:6]}@example.com"
    try:
        db.query(WorkerHeartbeat).delete()
        db.commit()

        enqueue_job(db, sid)
        payload = build_status_payload(db, sid)
        assert payload["state"] == "delayed"
        assert payload["message"] == "queued, waiting for the processing service"

        health_no_hb = get_queue_and_worker_health(db)
        assert health_no_hb["worker_alive"] is False
        assert health_no_hb["worker_alert"] == "jobs waiting but no heartbeat for 2 min"
        assert health_no_hb["oldest_queued_job_age"] is not None
        for k in ("queue_depth", "running", "failed_in_24h", "median_job_duration_sec"):
            assert k in health_no_hb

        # Record live heartbeat -> worker_alive flips True and alert clears
        record_heartbeat(db, "test-worker-01", status="alive", concurrency=2)
        payload_alive = build_status_payload(db, sid)
        assert payload_alive["state"] == "queued"
        health_alive = get_queue_and_worker_health(db)
        assert health_alive["worker_alive"] is True
        assert health_alive["worker_alert"] is None

        # Verify /api/admin/health/detail surfaces worker metrics
        bootstrap_admin_user(db, email=admin_email, password="AdminStrongPw!123", role="admin", must_change_password=False)
        client = TestClient(app)
        tok = client.post("/api/auth/admin/login", json={"email": admin_email, "password": "AdminStrongPw!123"}).json()["access_token"]
        h_res = client.get("/api/admin/health/detail", headers={"Authorization": f"Bearer {tok}"})
        assert h_res.status_code == 200
        body = h_res.json()
        assert body["worker_alive"] is True
        assert "queue" in body and "failed_in_24h" in body["queue"]
    finally:
        db.query(WorkerHeartbeat).filter(WorkerHeartbeat.worker_id == "test-worker-01").delete()
        u = db.query(User).filter(User.email == admin_email).first()
        if u:
            db.delete(u)
        _cleanup_session(db, sid)
        db.close()


def test_worker_mode_app_import_does_not_load_heavy_ml_libs():
    """Amendment 5: importing FastAPI app with PROCESSING_MODE=worker must NOT import av/cv2/mediapipe/faster_whisper."""
    env = os.environ.copy()
    env["PROCESSING_MODE"] = "worker"
    env["ENVIRONMENT"] = "test"
    code = (
        "import sys; "
        "import backend.app.main; "
        "forbidden = [m for m in ('av','cv2','mediapipe','faster_whisper') if m in sys.modules]; "
        "assert not forbidden, f'Heavy ML libs imported in web tier: {forbidden}'; "
        "print('IMPORT_ISOLATION_OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}"
    assert "IMPORT_ISOLATION_OK" in proc.stdout


def test_worker_media_endpoints_token_auth():
    db = SessionLocal()
    sid = _make_session(db, status="RECORDED")
    rec = settings.STORAGE_DIR / "recordings" / f"{sid}_interview.webm"
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.write_bytes(b"\x1a\x45\xdf\xa3worker-video-bytes")
    try:
        client = TestClient(app)
        assert client.get(f"/api/worker/recordings/{sid}").status_code == 401
        wrong_tok = mint_worker_token(job_id="j1", session_id="other_session")
        assert client.get(f"/api/worker/recordings/{sid}", headers={"X-Worker-Token": wrong_tok}).status_code == 401

        good_tok = mint_worker_token(job_id="j1", session_id=sid)
        ok = client.get(f"/api/worker/recordings/{sid}", headers={"X-Worker-Token": good_tok})
        assert ok.status_code == 200
        assert ok.content.startswith(b"\x1a\x45\xdf\xa3")

        up = client.put(
            f"/api/worker/artifacts/{sid}/reports",
            headers={"X-Worker-Token": good_tok},
            files={"file": ("report.pdf", b"%PDF-1.4 fake", "application/pdf")},
        )
        assert up.status_code == 200
    finally:
        rec.unlink(missing_ok=True)
        (settings.STORAGE_DIR / "reports" / f"{sid}_reports.pdf").unlink(missing_ok=True)
        _cleanup_session(db, sid)
        db.close()


def test_be2_no_threading_lock_across_await_in_job_queue():
    import ast

    src = Path("backend/app/services/job_queue.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.With):
            ctx_src = ast.unparse(node)
            if "self._lock" in ctx_src or "_GPU_LOCK" in ctx_src:
                has_await = any(isinstance(child, ast.Await) for child in ast.walk(node))
                assert not has_await, f"Sync lock held across await: {ctx_src}"
    assert "with _GPU_LOCK:" not in src
