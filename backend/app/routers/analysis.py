"""API endpoints for durable video/audio analysis job orchestration and status polling (P3)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.core.errors import AppError
from backend.app.db.database import get_db
from backend.app.db.models import InterviewSession, User
from backend.app.services.authorization import (
    ADMIN_ROLES,
    enforce_session_access,
    get_user_when_auth_enabled,
)
from backend.app.services.durable_job_queue import (
    build_status_payload,
    enqueue_job,
    get_queue_and_worker_health,
    is_worker_alive,
    retry_session_job,
)

router = APIRouter(prefix="/api/analysis", tags=["Analysis"])


def _allow_inline_processing() -> bool:
    """AppSail / production / worker mode MUST NEVER run heavy ML analysis inline."""
    if (settings.ENVIRONMENT or "").strip().lower() == "production":
        return False
    return (settings.PROCESSING_MODE or "inline").strip().lower() == "inline"


@router.post("/{sid}/run", response_model=Dict[str, Any])
async def run_session_analysis(
    sid: str,
    background_tasks: BackgroundTasks,
    current_user: Optional[User] = Depends(get_user_when_auth_enabled),
    db: Session = Depends(get_db),
):
    """Idempotently enqueue analysis in durable processing_jobs table (inline ONLY in local dev)."""
    enforce_session_access(
        db.query(InterviewSession).filter(InterviewSession.id == sid).first(),
        current_user,
    )
    job = enqueue_job(db, session_id=sid, kind="FULL_ANALYSIS")

    if _allow_inline_processing():
        # Inline mode for local workstation / unit tests (never triggered in worker or production mode)
        from backend.app.services.job_queue import job_queue

        job_queue.enqueue(session_id=sid, job_type="FULL_ANALYSIS")
        job_queue.start_workers()
        state = job.status.lower()
        msg = "Analysis scheduled inline (local mode)."
    else:
        alive = is_worker_alive(db)
        state = job.status.lower() if alive else "delayed"
        msg = (
            "Analysis queued for processing worker."
            if alive
            else "queued, waiting for the processing service"
        )

    return {
        "status": "DELAYED" if state == "delayed" else job.status,
        "state": state,
        "job_id": job.id,
        "session_id": sid,
        "stage": msg,
        "message": msg,
    }


@router.post("/{sid}/retry", status_code=202, response_model=Dict[str, Any])
async def retry_session_analysis(
    sid: str,
    current_user: Optional[User] = Depends(get_user_when_auth_enabled),
    db: Session = Depends(get_db),
):
    """Reset a FAILED job back to QUEUED (or return the active job) and trigger processing."""
    enforce_session_access(
        db.query(InterviewSession).filter(InterviewSession.id == sid).first(),
        current_user,
    )
    job = retry_session_job(db, sid)
    if _allow_inline_processing():
        from backend.app.services.job_queue import job_queue

        job_queue.enqueue(session_id=sid, job_type="FULL_ANALYSIS")
        job_queue.start_workers()

    alive = True if _allow_inline_processing() else is_worker_alive(db)
    state = "delayed" if (job.status in ("QUEUED", "RETRYING") and not alive) else job.status.lower()
    return {
        "status": "DELAYED" if state == "delayed" else job.status,
        "state": state,
        "job_id": job.id,
        "session_id": sid,
        "stage": "queued, waiting for the processing service" if state == "delayed" else job.stage,
        "message": "Analysis job re-queued for retry.",
    }


@router.get("/{sid}/status", response_model=Dict[str, Any])
def get_analysis_status(
    sid: str,
    current_user: Optional[User] = Depends(get_user_when_auth_enabled),
    db: Session = Depends(get_db),
):
    """Read durable analysis job status directly from DB (survives restarts; surfaces 'delayed')."""
    enforce_session_access(
        db.query(InterviewSession).filter(InterviewSession.id == sid).first(),
        current_user,
    )
    payload = build_status_payload(db, sid)
    if payload is not None:
        return payload

    # No durable job row yet (legacy session or not started)
    session = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
    if session and session.interview_status == "ANALYZED":
        return {
            "session_id": sid,
            "state": "completed",
            "status": "COMPLETED",
            "overall_status": "COMPLETED",
            "stage": "Analysis Completed",
            "message": "Analysis Completed",
            "percent": 100,
            "video_progress": 1.0,
            "audio_progress": 1.0,
            "video_pct": 100,
            "audio_pct": 100,
            "attempts": 0,
            "max_attempts": int(settings.WORKER_JOB_MAX_ATTEMPTS),
            "eta_seconds": 0,
            "error": None,
            "worker_alive": True,
            "video": {"status": "COMPLETED", "progress": 1.0},
            "audio": {"status": "COMPLETED", "progress": 1.0},
        }
    return {
        "session_id": sid,
        "state": "not_started",
        "status": "NOT_STARTED",
        "overall_status": "NOT_STARTED",
        "stage": "Waiting to start...",
        "message": "Waiting to start...",
        "percent": 0,
        "video_progress": 0.0,
        "audio_progress": 0.0,
        "video_pct": 0,
        "audio_pct": 0,
        "attempts": 0,
        "max_attempts": int(settings.WORKER_JOB_MAX_ATTEMPTS),
        "eta_seconds": None,
        "error": None,
        "worker_alive": True if _allow_inline_processing() else is_worker_alive(db),
        "video": {"status": "PENDING", "progress": 0.0},
        "audio": {"status": "PENDING", "progress": 0.0},
    }


@router.get("/jobs/stats", response_model=Dict[str, Any])
def get_queue_stats(
    current_user: Optional[User] = Depends(get_user_when_auth_enabled),
    db: Session = Depends(get_db),
):
    """Retrieve durable queue depth, running jobs, failed-in-24h, median duration & worker heartbeat status."""
    if settings.AUTH_ENABLED and (current_user is None or current_user.role not in ADMIN_ROLES):
        raise AppError(status_code=403, code="forbidden_role", message="Administrator privileges required.")
    return get_queue_and_worker_health(db)
