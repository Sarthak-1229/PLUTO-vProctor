"""Durable PostgreSQL/SQLite background job queue with SKIP LOCKED claiming, heartbeats, and reconciler."""
from __future__ import annotations

import datetime
import logging
import socket
import statistics
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.models import InterviewSession, ProcessingJob, WorkerHeartbeat

logger = logging.getLogger("pluto.durable_queue")

ACTIVE_STATUSES = ("QUEUED", "RUNNING", "RETRYING")


def _utcnow_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def get_active_job_for_session(db: Session, session_id: str) -> Optional[ProcessingJob]:
    return (
        db.query(ProcessingJob)
        .filter(
            ProcessingJob.session_id == session_id,
            ProcessingJob.status.in_(ACTIVE_STATUSES),
        )
        .order_by(ProcessingJob.created_at.desc())
        .first()
    )


def get_latest_job_for_session(db: Session, session_id: str) -> Optional[ProcessingJob]:
    return (
        db.query(ProcessingJob)
        .filter(ProcessingJob.session_id == session_id)
        .order_by(ProcessingJob.created_at.desc())
        .first()
    )


def enqueue_job(
    db: Session,
    session_id: str,
    *,
    kind: str = "FULL_ANALYSIS",
    max_attempts: Optional[int] = None,
) -> ProcessingJob:
    """Idempotently enqueue a durable analysis job (enforced by partial unique DB index)."""
    existing = get_active_job_for_session(db, session_id)
    if existing is not None:
        return existing

    now = _utcnow_naive()
    job = ProcessingJob(
        id=f"pjob_{uuid.uuid4().hex[:16]}",
        session_id=session_id,
        kind=kind,
        status="QUEUED",
        stage="Queued for analysis",
        video_progress=0.0,
        audio_progress=0.0,
        percent=0,
        attempts=0,
        max_attempts=int(max_attempts if max_attempts is not None else settings.WORKER_JOB_MAX_ATTEMPTS),
        run_after=now,
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    try:
        db.commit()
        db.refresh(job)
        return job
    except IntegrityError:
        db.rollback()
        existing = get_active_job_for_session(db, session_id)
        if existing is not None:
            return existing
        raise


def enqueue_market_ingest_job(
    db: Session,
    *,
    payload: Optional[Dict[str, Any]] = None,
    max_attempts: int = 2,
) -> ProcessingJob:
    """Idempotently enqueue a durable MARKET_INGEST job (session_id=None)."""
    active_market_jobs = (
        db.query(ProcessingJob)
        .filter(
            ProcessingJob.kind == "MARKET_INGEST",
            ProcessingJob.status.in_(ACTIVE_STATUSES),
        )
        .order_by(ProcessingJob.created_at.desc())
    )
    existing = active_market_jobs.first()
    if existing is not None:
        return existing

    now = _utcnow_naive()
    job = ProcessingJob(
        id=f"mjob_{uuid.uuid4().hex[:14]}",
        session_id=None,
        kind="MARKET_INGEST",
        payload_json=payload or {},
        status="QUEUED",
        stage="Queued for market ingestion",
        video_progress=0.0,
        audio_progress=0.0,
        percent=0,
        attempts=0,
        max_attempts=max_attempts,
        run_after=now,
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = active_market_jobs.first()
        if existing is None:
            raise
        return existing
    db.refresh(job)
    return job


def claim_next_job(db: Session, worker_id: str) -> Optional[ProcessingJob]:
    """Atomically claim one due job using FOR UPDATE SKIP LOCKED (Postgres) or conditional UPDATE (SQLite)."""
    now = _utcnow_naive()
    dialect = (db.bind.dialect.name if db.bind is not None else "sqlite").lower()

    if dialect.startswith("postgres"):
        row = db.execute(
            text(
                """
                SELECT id FROM processing_jobs
                WHERE status IN ('QUEUED', 'RETRYING') AND run_after <= :now
                ORDER BY created_at ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ),
            {"now": now},
        ).fetchone()
        if not row:
            db.rollback()
            return None
        job_id = row[0]
        db.execute(
            text(
                """
                UPDATE processing_jobs
                SET status = 'RUNNING',
                    locked_by = :worker_id,
                    locked_at = :now,
                    attempts = attempts + 1,
                    stage = 'Worker claimed job',
                    updated_at = :now
                WHERE id = :job_id
                """
            ),
            {"worker_id": worker_id, "now": now, "job_id": job_id},
        )
        db.commit()
        return db.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()

    # SQLite fallback: atomic conditional UPDATE checking rowcount == 1
    candidates = (
        db.query(ProcessingJob.id)
        .filter(
            ProcessingJob.status.in_(("QUEUED", "RETRYING")),
            ProcessingJob.run_after <= now,
        )
        .order_by(ProcessingJob.created_at.asc())
        .limit(5)
        .all()
    )
    for (cand_id,) in candidates:
        res = db.execute(
            text(
                """
                UPDATE processing_jobs
                SET status = 'RUNNING',
                    locked_by = :worker_id,
                    locked_at = :now,
                    attempts = attempts + 1,
                    stage = 'Worker claimed job',
                    updated_at = :now
                WHERE id = :job_id AND status IN ('QUEUED', 'RETRYING')
                """
            ),
            {"worker_id": worker_id, "now": now, "job_id": cand_id},
        )
        if res.rowcount == 1:
            db.commit()
            return db.query(ProcessingJob).filter(ProcessingJob.id == cand_id).first()
        db.rollback()
    return None


def update_job_progress(
    db: Session,
    job_id: str,
    *,
    video_progress: Optional[float] = None,
    audio_progress: Optional[float] = None,
    stage: Optional[str] = None,
) -> None:
    job = db.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
    if job is None:
        return
    if video_progress is not None:
        job.video_progress = max(0.0, min(1.0, float(video_progress)))
    if audio_progress is not None:
        job.audio_progress = max(0.0, min(1.0, float(audio_progress)))
    if stage is not None:
        job.stage = stage[:255]
    job.percent = int(round(((job.video_progress + job.audio_progress) / 2.0) * 100))
    job.updated_at = _utcnow_naive()
    db.commit()


def complete_job(db: Session, job_id: str, *, duration_seconds: Optional[float] = None) -> None:
    now = _utcnow_naive()
    job = db.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
    if job is None:
        return
    job.status = "COMPLETED"
    job.stage = "Ingestion Completed" if job.kind == "MARKET_INGEST" else "Analysis Completed"
    job.video_progress = 1.0
    job.audio_progress = 1.0
    job.percent = 100
    job.last_error = None
    job.locked_by = None
    job.locked_at = None
    if duration_seconds is not None:
        job.duration_seconds = max(0.0, round(float(duration_seconds), 3))
    elif job.created_at is not None:
        job.duration_seconds = max(0.0, round((now - job.created_at).total_seconds(), 3))
    job.completed_at = now
    job.updated_at = now
    db.commit()


def fail_job(db: Session, job_id: str, error_msg: str) -> Optional[ProcessingJob]:
    now = _utcnow_naive()
    job = db.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
    if job is None:
        return None
    truncated = str(error_msg)[:2000]
    job.last_error = truncated
    job.locked_by = None
    job.locked_at = None
    job.updated_at = now

    if int(job.attempts) < int(job.max_attempts):
        delay_sec = min(300, 15 * (2 ** max(0, int(job.attempts) - 1)))
        job.status = "RETRYING"
        job.run_after = now + datetime.timedelta(seconds=delay_sec)
        job.stage = f"Retry scheduled ({job.attempts}/{job.max_attempts}) in {delay_sec}s"
    else:
        job.status = "FAILED"
        job.stage = "Ingestion Failed" if job.kind == "MARKET_INGEST" else "Analysis Failed"
        job.completed_at = now
    db.commit()
    db.refresh(job)
    return job


def check_quota_deferral_ceiling(db: Session, job_id: str) -> tuple[bool, str]:
    """Return (ceiling_hit, reason) if a job has exceeded max quota deferrals or total wait time."""
    job = db.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
    if job is None:
        return False, ""
    meta = dict(job.payload_json) if isinstance(job.payload_json, dict) else {}
    count = int(meta.get("quota_defer_count", 0))
    first_iso = meta.get("quota_first_deferred_at")
    max_count = int(getattr(settings, "LLM_QUOTA_MAX_DEFERRALS", 60))
    max_secs = int(getattr(settings, "LLM_QUOTA_MAX_DEFERRAL_SECONDS", 7200))
    if count >= max_count:
        return True, f"max_deferrals_reached ({count}/{max_count})"
    if first_iso:
        try:
            first_dt = datetime.datetime.fromisoformat(str(first_iso))
            elapsed = (_utcnow_naive() - first_dt).total_seconds()
            if elapsed >= max_secs:
                return True, f"max_deferral_time_reached ({int(elapsed)}s/{max_secs}s)"
        except Exception:
            pass
    return False, ""


def defer_job_for_quota(
    db: Session,
    job_id: str,
    *,
    delay_seconds: int,
    reason: str,
) -> tuple[Optional[ProcessingJob], bool]:
    """Re-queue a job after a transient per-minute LLM quota block without burning crash attempts.

    Returns `(job, ceiling_hit)`. When `ceiling_hit` is True, the caller MUST fall back to Layer-3
    deterministic scoring instead of deferring forever.
    """
    now = _utcnow_naive()
    job = db.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
    if job is None:
        return None, False

    meta = dict(job.payload_json) if isinstance(job.payload_json, dict) else {}
    count = int(meta.get("quota_defer_count", 0))
    first_iso = meta.get("quota_first_deferred_at")
    max_count = int(getattr(settings, "LLM_QUOTA_MAX_DEFERRALS", 60))
    max_secs = int(getattr(settings, "LLM_QUOTA_MAX_DEFERRAL_SECONDS", 7200))

    elapsed = 0.0
    if first_iso:
        try:
            first_dt = datetime.datetime.fromisoformat(str(first_iso))
            elapsed = max(0.0, (now - first_dt).total_seconds())
        except Exception:
            elapsed = 0.0
    else:
        first_iso = now.isoformat()

    if count >= max_count or elapsed >= max_secs:
        job.last_error = f"LLMQuotaCeilingReached: {reason} (deferrals={count}, elapsed={int(elapsed)}s)"[:2000]
        job.stage = "Scoring capacity ceiling reached — falling back to algorithmic scoring"
        job.updated_at = now
        db.commit()
        db.refresh(job)
        return job, True

    meta["quota_defer_count"] = count + 1
    meta["quota_first_deferred_at"] = first_iso
    meta["quota_last_reason"] = str(reason)[:80]
    job.payload_json = meta

    wait_s = max(5, min(120, int(delay_seconds)))
    job.attempts = max(0, int(job.attempts) - 1)
    job.status = "RETRYING"
    job.locked_by = None
    job.locked_at = None
    job.run_after = now + datetime.timedelta(seconds=wait_s)
    job.last_error = f"LLMQuotaTransientError: {reason}"[:2000]
    job.stage = "waiting for scoring capacity"
    job.updated_at = now
    db.commit()
    db.refresh(job)
    return job, False


def release_job_lock(db: Session, job_id: str) -> None:
    """Release a running job's lock gracefully on worker SIGTERM so another worker can pick it up."""
    now = _utcnow_naive()
    job = db.query(ProcessingJob).filter(ProcessingJob.id == job_id, ProcessingJob.status == "RUNNING").first()
    if job is None:
        return
    job.status = "RETRYING"
    job.locked_by = None
    job.locked_at = None
    job.run_after = now
    job.stage = "Re-queued after worker shutdown"
    job.updated_at = now
    db.commit()


def retry_session_job(db: Session, session_id: str) -> ProcessingJob:
    """Reset a FAILED job back to QUEUED (or return active job / create a new one)."""
    active = get_active_job_for_session(db, session_id)
    if active is not None:
        return active
    latest = get_latest_job_for_session(db, session_id)
    now = _utcnow_naive()
    if latest is not None and latest.status == "FAILED":
        latest.status = "QUEUED"
        latest.stage = "Re-queued for retry"
        latest.attempts = 0
        latest.last_error = None
        latest.video_progress = 0.0
        latest.audio_progress = 0.0
        latest.percent = 0
        latest.locked_by = None
        latest.locked_at = None
        latest.completed_at = None
        latest.run_after = now
        latest.updated_at = now
        db.commit()
        db.refresh(latest)
        return latest
    return enqueue_job(db, session_id)


def reconcile_stuck_jobs(db: Session, *, lock_timeout_sec: Optional[int] = None) -> Dict[str, int]:
    """Release stale RUNNING locks and enqueue RECORDED sessions that lack an active/completed job."""
    now = _utcnow_naive()
    timeout_s = int(lock_timeout_sec if lock_timeout_sec is not None else settings.WORKER_LOCK_TIMEOUT_SEC)
    stale_cutoff = now - datetime.timedelta(seconds=timeout_s)

    released = 0
    dead_lettered = 0
    stale_jobs = (
        db.query(ProcessingJob)
        .filter(
            ProcessingJob.status == "RUNNING",
            ProcessingJob.locked_at.isnot(None),
            ProcessingJob.locked_at < stale_cutoff,
        )
        .all()
    )
    for job in stale_jobs:
        job.locked_by = None
        job.locked_at = None
        job.updated_at = now
        job.last_error = f"Worker lock expired after {timeout_s}s"
        if int(job.attempts) < int(job.max_attempts):
            job.status = "RETRYING"
            job.run_after = now
            job.stage = "Re-queued after stale worker lock"
            released += 1
        else:
            job.status = "FAILED"
            job.stage = "Analysis Failed (stale lock retries exhausted)"
            job.completed_at = now
            dead_lettered += 1
    if stale_jobs:
        db.commit()

    enqueued = 0
    recorded_sessions = (
        db.query(InterviewSession.id)
        .filter(InterviewSession.interview_status == "RECORDED")
        .all()
    )
    for (sid,) in recorded_sessions:
        has_job = (
            db.query(ProcessingJob.id)
            .filter(
                ProcessingJob.session_id == sid,
                ProcessingJob.status.in_(("QUEUED", "RUNNING", "RETRYING", "COMPLETED")),
            )
            .first()
        )
        if has_job is None:
            enqueue_job(db, sid)
            enqueued += 1

    return {"released_stale": released, "dead_lettered": dead_lettered, "enqueued_recorded": enqueued}


def record_heartbeat(
    db: Session,
    worker_id: str,
    *,
    status: str = "alive",
    current_job_id: Optional[str] = None,
    concurrency: int = 1,
    meta: Optional[Dict[str, Any]] = None,
) -> WorkerHeartbeat:
    now = _utcnow_naive()
    row = db.query(WorkerHeartbeat).filter(WorkerHeartbeat.worker_id == worker_id).first()
    if row is None:
        row = WorkerHeartbeat(
            worker_id=worker_id,
            hostname=socket.gethostname(),
            status=status,
            current_job_id=current_job_id,
            concurrency=int(concurrency),
            last_heartbeat_at=now,
            started_at=now,
            meta_json=meta or {},
        )
        db.add(row)
    else:
        row.status = status
        row.current_job_id = current_job_id
        row.concurrency = int(concurrency)
        row.last_heartbeat_at = now
        if meta is not None:
            row.meta_json = meta
    db.commit()
    db.refresh(row)
    return row


def is_worker_alive(db: Session, *, timeout_sec: Optional[int] = None) -> bool:
    now = _utcnow_naive()
    max_age = int(timeout_sec if timeout_sec is not None else settings.WORKER_HEARTBEAT_TIMEOUT_SEC)
    cutoff = now - datetime.timedelta(seconds=max_age)
    alive_row = (
        db.query(WorkerHeartbeat.worker_id)
        .filter(
            WorkerHeartbeat.status == "alive",
            WorkerHeartbeat.last_heartbeat_at >= cutoff,
        )
        .first()
    )
    return alive_row is not None


def get_queue_and_worker_health(db: Session) -> Dict[str, Any]:
    """Return durable queue + worker heartbeat metrics for /api/admin/health/detail and /jobs/stats."""
    now = _utcnow_naive()
    hb_timeout = int(settings.WORKER_HEARTBEAT_TIMEOUT_SEC)
    hb_cutoff = now - datetime.timedelta(seconds=hb_timeout)
    day_ago = now - datetime.timedelta(hours=24)

    queue_depth = db.query(ProcessingJob).filter(ProcessingJob.status.in_(("QUEUED", "RETRYING"))).count()
    running = db.query(ProcessingJob).filter(ProcessingJob.status == "RUNNING").count()
    completed_total = db.query(ProcessingJob).filter(ProcessingJob.status == "COMPLETED").count()
    failed_total = db.query(ProcessingJob).filter(ProcessingJob.status == "FAILED").count()
    total_jobs = db.query(ProcessingJob).count()
    failure_rate_pct = round((failed_total / total_jobs) * 100.0, 2) if total_jobs > 0 else 0.0
    failed_24h = (
        db.query(ProcessingJob)
        .filter(ProcessingJob.status == "FAILED", ProcessingJob.completed_at >= day_ago)
        .count()
    )
    oldest_queued = (
        db.query(ProcessingJob.created_at)
        .filter(ProcessingJob.status.in_(("QUEUED", "RETRYING")))
        .order_by(ProcessingJob.created_at.asc())
        .first()
    )
    oldest_age_sec = round(max(0.0, (now - oldest_queued[0]).total_seconds()), 1) if oldest_queued else None

    durations = [
        float(r[0])
        for r in db.query(ProcessingJob.duration_seconds)
        .filter(ProcessingJob.status == "COMPLETED", ProcessingJob.duration_seconds.isnot(None))
        .order_by(ProcessingJob.completed_at.desc())
        .limit(100)
        .all()
    ]
    median_dur = round(float(statistics.median(durations)), 2) if durations else None

    active_workers = (
        db.query(WorkerHeartbeat)
        .filter(WorkerHeartbeat.status == "alive", WorkerHeartbeat.last_heartbeat_at >= hb_cutoff)
        .all()
    )
    worker_alive = len(active_workers) > 0
    worker_alert = None
    if queue_depth > 0 and not worker_alive:
        worker_alert = "jobs waiting but no heartbeat for 2 min"

    return {
        "processing_mode": settings.PROCESSING_MODE,
        "worker_alive": worker_alive,
        "active_workers_count": len(active_workers),
        "oldest_queued_job_age": oldest_age_sec,
        "worker_alert": worker_alert,
        "queue_depth": queue_depth,
        "running": running,
        "total_jobs": total_jobs,
        "completed_total": completed_total,
        "failed_total": failed_total,
        "failure_rate_pct": failure_rate_pct,
        "failed_in_24h": failed_24h,
        "median_job_duration_sec": median_dur,
    }


def build_status_payload(db: Session, session_id: str) -> Optional[Dict[str, Any]]:
    """Build candidate-facing status payload directly from DB (survives web restarts)."""
    job = get_latest_job_for_session(db, session_id)
    if job is None:
        return None

    mode = (settings.PROCESSING_MODE or "inline").strip().lower()
    worker_ok = True if mode == "inline" else is_worker_alive(db)
    is_quota_waiting = (
        job.status == "RETRYING"
        and "LLMQuotaTransientError" in str(job.last_error or "")
    )
    is_delayed = job.status in ("QUEUED", "RETRYING") and not worker_ok and not is_quota_waiting

    if is_quota_waiting:
        state = "waiting_for_capacity"
        message = "waiting for scoring capacity"
    elif is_delayed:
        state = "delayed"
        message = "queued, waiting for the processing service"
    else:
        state = job.status.lower()
        message = job.stage
    eta_seconds = None
    if job.status == "RUNNING":
        remaining = max(0.0, 1.0 - (job.percent / 100.0))
        eta_seconds = int(round(remaining * 45))
    elif is_quota_waiting and job.run_after is not None:
        now = _utcnow_naive()
        eta_seconds = max(5, int(round((job.run_after - now).total_seconds())))
    elif job.status in ("QUEUED", "RETRYING") and worker_ok:
        eta_seconds = 60

    return {
        "session_id": session_id,
        "job_id": job.id,
        "state": state,
        "status": "WAITING_FOR_CAPACITY" if is_quota_waiting else ("DELAYED" if is_delayed else job.status),
        "overall_status": "WAITING_FOR_CAPACITY" if is_quota_waiting else ("DELAYED" if is_delayed else job.status),
        "stage": message,
        "message": message,
        "percent": int(job.percent),
        "video_progress": float(job.video_progress),
        "audio_progress": float(job.audio_progress),
        "video_pct": int(round(float(job.video_progress) * 100)),
        "audio_pct": int(round(float(job.audio_progress) * 100)),
        "attempts": int(job.attempts),
        "max_attempts": int(job.max_attempts),
        "eta_seconds": eta_seconds,
        "locked_by": job.locked_by,
        "error": job.last_error,
        "worker_alive": worker_ok,
        "video": {"status": job.status, "progress": float(job.video_progress)},
        "audio": {"status": job.status, "progress": float(job.audio_progress)},
    }
