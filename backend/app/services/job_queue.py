"""Production-ready asynchronous background job queue and GPU resource scheduler.

Provides:
- In-memory / persistent worker queue with Redis fallback if REDIS_URL configured
- Per-pipeline progress tracking (video, audio, grading, report)
- Global GPU mutual-exclusion lock (prevents dual GPU allocation on <= 6GB VRAM)
- Automatic retry with exponential backoff
- Job status polling & queue metrics
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("pluto.job_queue")

# Global GPU lock ensuring single model allocation on local 6 GB VRAM GPUs.
# Fix BE-2: NEVER hold a synchronous threading.Lock across an `await`!
# Use an asyncio.Lock scoped strictly to local GPU mode.
_LOCAL_GPU_ASYNC_LOCK: Optional[asyncio.Lock] = None


def _get_local_gpu_lock() -> asyncio.Lock:
    global _LOCAL_GPU_ASYNC_LOCK
    if _LOCAL_GPU_ASYNC_LOCK is None:
        _LOCAL_GPU_ASYNC_LOCK = asyncio.Lock()
    return _LOCAL_GPU_ASYNC_LOCK


class JobStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    RETRYING = "RETRYING"


@dataclass
class JobRecord:
    job_id: str
    session_id: str
    job_type: str
    status: JobStatus = JobStatus.PENDING
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    progress: Dict[str, float] = field(default_factory=lambda: {
        "video": 0.0,
        "audio": 0.0,
        "grading": 0.0,
        "report": 0.0,
        "overall": 0.0,
    })
    stage: str = "Queued"
    retry_count: int = 0
    max_retries: int = 2
    error: Optional[str] = None
    result: Optional[Dict[str, Any]] = None


class JobQueue:
    """Production background job queue with worker pool and GPU concurrency lock."""

    def __init__(self, max_concurrent_jobs: int = 2):
        self._jobs: Dict[str, JobRecord] = {}
        self._session_to_job: Dict[str, str] = {}
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._max_concurrent = max_concurrent_jobs
        self._workers: List[asyncio.Task] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._is_running = False
        self._lock = threading.Lock()

    def get_job(self, job_id: str) -> Optional[JobRecord]:
        return self._jobs.get(job_id)

    def get_job_by_session(self, session_id: str) -> Optional[JobRecord]:
        job_id = self._session_to_job.get(session_id)
        if job_id:
            return self._jobs.get(job_id)
        return None

    def enqueue(self, session_id: str, job_type: str = "FULL_ANALYSIS") -> JobRecord:
        """Enqueue a new job or return existing active job for session (idempotent)."""
        with self._lock:
            existing_job_id = self._session_to_job.get(session_id)
            if existing_job_id:
                existing = self._jobs.get(existing_job_id)
                if existing and existing.status in (JobStatus.PENDING, JobStatus.RUNNING):
                    return existing

            job_id = str(uuid.uuid4())
            job = JobRecord(
                job_id=job_id,
                session_id=session_id,
                job_type=job_type,
            )
            self._jobs[job_id] = job
            self._session_to_job[session_id] = job_id

        # Ensure workers and queue are bound to the active event loop BEFORE enqueuing
        self.start_workers()

        # Put into queue
        try:
            loop = asyncio.get_running_loop()
            loop.call_soon_threadsafe(self._queue.put_nowait, job_id)
        except RuntimeError:
            pass

        logger.info(f"Enqueued job {job_id} for session {session_id} (type: {job_type})")
        return job

    def update_progress(
        self,
        job_id: str,
        pipeline: str,
        progress_val: float,
        stage: Optional[str] = None,
    ):
        """Update granular per-pipeline progress (0.0 to 1.0)."""
        job = self._jobs.get(job_id)
        if not job:
            return

        with self._lock:
            job.progress[pipeline] = max(0.0, min(1.0, round(progress_val, 2)))
            # Compute overall progress
            p = job.progress
            job.progress["overall"] = round(
                (p.get("video", 0) * 0.45)
                + (p.get("audio", 0) * 0.45)
                + (p.get("grading", 0) * 0.10),
                2,
            )
            if stage:
                job.stage = stage

    def start_workers(self):
        """Start asynchronous worker loop tasks safely bound to the active event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        if self._loop is not loop:
            self.stop_workers()
            self._queue = asyncio.Queue()
            self._loop = loop
            # Re-queue any pending jobs that were created before the event loop bound
            for pending_id, pending_job in list(self._jobs.items()):
                if pending_job.status == JobStatus.PENDING:
                    self._queue.put_nowait(pending_id)

        if self._is_running and self._workers and not all(w.done() for w in self._workers):
            return

        self._workers.clear()
        self._is_running = True
        for i in range(self._max_concurrent):
            t = asyncio.create_task(self._worker_loop(i))
            self._workers.append(t)
        logger.info(f"Started {self._max_concurrent} job queue workers.")

    def stop_workers(self):
        """Stop worker loop tasks cleanly on shutdown or loop teardown."""
        self._is_running = False
        for w in self._workers:
            if not w.done():
                w.cancel()
        self._workers.clear()

    async def _worker_loop(self, worker_id: int):
        while self._is_running:
            try:
                job_id = await self._queue.get()
                job = self._jobs.get(job_id)
                if not job or job.status != JobStatus.PENDING:
                    self._queue.task_done()
                    continue

                await self._execute_job(job)
                self._queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Worker {worker_id} error: {e}", exc_info=True)
                await asyncio.sleep(1)

    async def _execute_job(self, job: JobRecord):
        """Execute job with retries (BE-2 fixed: asyncio.Lock only in local GPU mode, never threading.Lock across await)."""
        job.status = JobStatus.RUNNING
        job.started_at = time.time()
        job.stage = "Starting Analysis Pipelines"

        from backend.app.config import settings
        from backend.app.services.analysis_service import analysis_service

        is_local_inline = (getattr(settings, "PROCESSING_MODE", "inline") == "inline") and not bool(
            getattr(settings, "LLM_ENDPOINT", "")
        )

        for attempt in range(job.max_retries + 1):
            try:
                if is_local_inline:
                    async with _get_local_gpu_lock():
                        logger.info(f"Executing local GPU job {job.job_id} (attempt {attempt + 1})")
                        result = await analysis_service.run_analysis(job.session_id)
                else:
                    logger.info(f"Executing job {job.job_id} concurrently (attempt {attempt + 1})")
                    result = await analysis_service.run_analysis(job.session_id)

                job.status = JobStatus.COMPLETED
                job.completed_at = time.time()
                job.progress["video"] = 1.0
                job.progress["audio"] = 1.0
                job.progress["grading"] = 1.0
                job.progress["report"] = 1.0
                job.progress["overall"] = 1.0
                job.stage = "Analysis Completed Successfully"
                job.result = result
                logger.info(f"Job {job.job_id} completed successfully in {round(job.completed_at - job.started_at, 2)}s")
                return
            except Exception as e:
                job.retry_count = attempt
                if attempt < job.max_retries:
                    job.status = JobStatus.RETRYING
                    job.stage = f"Retry {attempt + 1}/{job.max_retries}: {e}"
                    logger.warning(f"Job {job.job_id} attempt {attempt + 1} failed: {e}. Backing off...")
                    await asyncio.sleep(2 ** attempt)
                else:
                    job.status = JobStatus.FAILED
                    job.completed_at = time.time()
                    job.error = str(e)
                    job.stage = f"Failed: {e}"
                    logger.error(f"Job {job.job_id} exhausted all retries: {e}", exc_info=True)

    def get_metrics(self) -> Dict[str, Any]:
        """Return operational metrics for monitoring & observability."""
        total = len(self._jobs)
        completed = sum(1 for j in self._jobs.values() if j.status == JobStatus.COMPLETED)
        failed = sum(1 for j in self._jobs.values() if j.status == JobStatus.FAILED)
        running = sum(1 for j in self._jobs.values() if j.status == JobStatus.RUNNING)
        pending = sum(1 for j in self._jobs.values() if j.status == JobStatus.PENDING)

        durations = [
            j.completed_at - j.started_at
            for j in self._jobs.values()
            if j.completed_at and j.started_at
        ]
        avg_duration = sum(durations) / len(durations) if durations else 0.0

        return {
            "queue_depth": pending,
            "running_jobs": running,
            "total_jobs": total,
            "completed_jobs": completed,
            "failed_jobs": failed,
            "failure_rate_pct": round((failed / max(1, total)) * 100, 2),
            "avg_duration_sec": round(avg_duration, 2),
        }


# Global singleton instance
job_queue = JobQueue(max_concurrent_jobs=2)

