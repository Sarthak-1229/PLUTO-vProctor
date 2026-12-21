#!/usr/bin/env python3
"""Dedicated PLUTO vProctor background processing worker (P3).

Polls `processing_jobs` in PostgreSQL (FOR UPDATE SKIP LOCKED) or SQLite (local/test),
sends periodic heartbeats every 30s, reconciles stale locks & stuck RECORDED sessions,
fetches recordings via authenticated AppSail worker-only streaming endpoints (Amendment 1),
runs video + audio pipelines + idempotent grading, and handles SIGTERM gracefully.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import httpx

from backend.app.config import settings
from backend.app.db.database import SessionLocal
from backend.app.services.durable_job_queue import (
    claim_next_job,
    complete_job,
    fail_job,
    reconcile_stuck_jobs,
    record_heartbeat,
    release_job_lock,
    update_job_progress,
)
from backend.app.services.worker_auth import mint_worker_token

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("pluto.worker")


def _download_recording_for_job(job_id: str, session_id: str) -> Optional[Path]:
    """Stream recording from AppSail worker-only endpoint (or read local storage in dev)."""
    base_url = (getattr(settings, "WORKER_API_BASE_URL", "") or "").strip().rstrip("/")
    if not base_url:
        local_candidate = settings.STORAGE_DIR / "recordings" / f"{session_id}_interview.webm"
        return local_candidate if local_candidate.exists() else None

    token = mint_worker_token(job_id=job_id, session_id=session_id)
    url = f"{base_url}/api/worker/recordings/{session_id}"
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f"pluto_wrk_{session_id}_", suffix=".webm")
    os.close(tmp_fd)
    dest = Path(tmp_name)
    max_bytes = int(settings.MAX_VIDEO_UPLOAD_BYTES)
    total = 0
    try:
        with httpx.Client(timeout=120.0) as client:
            with client.stream("GET", url, headers={"X-Worker-Token": token}) as resp:
                resp.raise_for_status()
                with open(dest, "wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(f"Downloaded recording exceeded max cap ({max_bytes} bytes).")
                        fh.write(chunk)
        return dest
    except Exception:
        dest.unlink(missing_ok=True)
        raise


def process_claimed_job(job_id: str, session_id: str, *, worker_id: str) -> None:
    """Execute one claimed processing job idempotently and update DB status/duration."""
    from backend.app.services.analysis_service import analysis_service

    started = time.monotonic()
    downloaded_temp: Optional[Path] = None
    is_remote = bool((getattr(settings, "WORKER_API_BASE_URL", "") or "").strip())

    def _progress_hook(*, video_progress: Optional[float] = None, audio_progress: Optional[float] = None, stage: Optional[str] = None):
        with SessionLocal() as pdb:
            update_job_progress(pdb, job_id, video_progress=video_progress, audio_progress=audio_progress, stage=stage)

    try:
        _progress_hook(stage="Fetching recording for analysis")
        video_path = _download_recording_for_job(job_id, session_id)
        if is_remote and video_path is not None:
            downloaded_temp = video_path

        asyncio.run(
            analysis_service.run_analysis(
                session_id,
                video_path_override=video_path,
                progress_hook=_progress_hook,
            )
        )
        duration = time.monotonic() - started
        with SessionLocal() as cdb:
            complete_job(cdb, job_id, duration_seconds=duration)
        logger.info("Worker %s completed job %s (session=%s) in %.2fs", worker_id, job_id, session_id, duration)
    except Exception as exc:
        logger.exception("Worker %s failed job %s (session=%s): %s", worker_id, job_id, session_id, exc)
        with SessionLocal() as fdb:
            fail_job(fdb, job_id, f"{type(exc).__name__}: {exc}")
    finally:
        if downloaded_temp is not None:
            downloaded_temp.unlink(missing_ok=True)


class WorkerDaemon:
    def __init__(self, worker_id: Optional[str] = None, concurrency: Optional[int] = None) -> None:
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
        self.concurrency = int(concurrency if concurrency is not None else settings.WORKER_CONCURRENCY)
        self._stop_event = threading.Event()
        self._active_lock = threading.Lock()
        self._active_job_ids: set[str] = set()

    def stop(self) -> None:
        self._stop_event.set()

    def _heartbeat_loop(self) -> None:
        interval = int(settings.WORKER_HEARTBEAT_INTERVAL_SEC)
        while not self._stop_event.is_set():
            try:
                with self._active_lock:
                    cur = next(iter(self._active_job_ids), None)
                    active_cnt = len(self._active_job_ids)
                with SessionLocal() as db:
                    record_heartbeat(
                        db,
                        self.worker_id,
                        status="alive",
                        current_job_id=cur,
                        concurrency=self.concurrency,
                        meta={"active_jobs": active_cnt},
                    )
            except Exception as exc:
                logger.warning("Heartbeat write failed: %s", exc)
            self._stop_event.wait(interval)

    def _run_job_wrapper(self, job_id: str, session_id: str) -> None:
        with self._active_lock:
            self._active_job_ids.add(job_id)
        try:
            process_claimed_job(job_id, session_id, worker_id=self.worker_id)
        finally:
            with self._active_lock:
                self._active_job_ids.discard(job_id)

    def run_forever(self) -> None:
        logger.info("Starting PLUTO worker %s (concurrency=%d)", self.worker_id, self.concurrency)
        try:
            with SessionLocal() as db:
                summary = reconcile_stuck_jobs(db)
                logger.info("Startup reconciler summary: %s", summary)
                record_heartbeat(db, self.worker_id, status="alive", concurrency=self.concurrency)
        except Exception as exc:
            logger.warning("Startup reconciliation skipped/error: %s", exc)

        hb_thread = threading.Thread(target=self._heartbeat_loop, name="pluto-worker-heartbeat", daemon=True)
        hb_thread.start()

        poll_sec = float(settings.WORKER_POLL_INTERVAL_SEC)
        last_reconcile = time.monotonic()

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            while not self._stop_event.is_set():
                if time.monotonic() - last_reconcile >= 60.0:
                    last_reconcile = time.monotonic()
                    try:
                        with SessionLocal() as rdb:
                            reconcile_stuck_jobs(rdb)
                    except Exception as exc:
                        logger.warning("Periodic reconcile error: %s", exc)

                with self._active_lock:
                    free_slots = self.concurrency - len(self._active_job_ids)
                if free_slots <= 0:
                    self._stop_event.wait(poll_sec)
                    continue

                claimed = None
                try:
                    with SessionLocal() as db:
                        claimed = claim_next_job(db, self.worker_id)
                except Exception as exc:
                    logger.warning("Claim query failed: %s", exc)
                    self._stop_event.wait(poll_sec)
                    continue

                if claimed is None:
                    self._stop_event.wait(poll_sec)
                    continue

                pool.submit(self._run_job_wrapper, claimed.id, claimed.session_id)

        # Graceful shutdown: release any still-held job locks and mark worker stopped
        with self._active_lock:
            held = list(self._active_job_ids)
        with SessionLocal() as db:
            for jid in held:
                release_job_lock(db, jid)
            record_heartbeat(db, self.worker_id, status="stopped", concurrency=self.concurrency)
        logger.info("Worker %s stopped gracefully (released %d lock(s)).", self.worker_id, len(held))


def main() -> int:
    daemon = WorkerDaemon()

    def _handle_sig(_signum, _frame):
        logger.info("Shutdown signal received; draining worker...")
        daemon.stop()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    daemon.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
