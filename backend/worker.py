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
    defer_job_for_quota,
    fail_job,
    reconcile_stuck_jobs,
    record_heartbeat,
    release_job_lock,
    update_job_progress,
)
from backend.app.services.worker_auth import mint_worker_token

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("pluto.worker")


def _download_recording_for_job(
    job_id: str,
    session_id: str,
    *,
    chunk_bytes: Optional[int] = None,
    max_retries_per_chunk: int = 4,
    client_override: Optional[httpx.Client] = None,
    sleep_fn=time.sleep,
) -> Optional[Path]:
    """Resumable HTTP Range download from AppSail worker endpoint with size + SHA-256 verification.

    Stays safely within Zoho Catalyst AppSail's 30 s per-request HTTP timeout by fetching
    5 MB Range chunks (`206 Partial Content`), retrying from the last received byte on
    transient errors, and failing cleanly (removing temp file) on checksum mismatch.
    """
    import hashlib

    base_url = (getattr(settings, "WORKER_API_BASE_URL", "") or "").strip().rstrip("/")
    if not base_url:
        local_candidate = settings.STORAGE_DIR / "recordings" / f"{session_id}_interview.webm"
        return local_candidate if local_candidate.exists() else None

    token = mint_worker_token(job_id=job_id, session_id=session_id)
    url = f"{base_url}/api/worker/recordings/{session_id}"
    part_size = int(chunk_bytes or getattr(settings, "WORKER_RANGE_CHUNK_BYTES", 5 * 1024 * 1024))
    max_bytes = int(settings.MAX_VIDEO_UPLOAD_BYTES)

    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f"pluto_wrk_{session_id}_", suffix=".webm")
    os.close(tmp_fd)
    dest = Path(tmp_name)

    own_client = client_override is None
    client = client_override or httpx.Client(timeout=25.0)
    offset = 0
    expected_total: Optional[int] = None
    expected_sha256: Optional[str] = None
    hasher = hashlib.sha256()

    try:
        with open(dest, "wb") as fh:
            while expected_total is None or offset < expected_total:
                req_end = offset + part_size - 1
                if expected_total is not None:
                    req_end = min(req_end, expected_total - 1)
                headers = {
                    "X-Worker-Token": token,
                    "X-Job-Id": job_id,
                }

                chunk_ok = False
                last_err: Optional[Exception] = None
                for attempt in range(max_retries_per_chunk + 1):
                    # A failed stream can already have written part of this range.
                    headers["Range"] = f"bytes={offset}-{req_end}"
                    try:
                        with client.stream("GET", url, headers=headers) as resp:
                            if resp.status_code not in (200, 206):
                                raise httpx.HTTPStatusError(
                                    f"Unexpected HTTP {resp.status_code} during Range download",
                                    request=resp.request,
                                    response=resp,
                                )
                            tot_hdr = resp.headers.get("X-Content-Length-Total")
                            if not tot_hdr or not 0 < int(tot_hdr) <= max_bytes:
                                raise ValueError("Missing or invalid recording size.")
                            if expected_total is not None and int(tot_hdr) != expected_total:
                                raise ValueError("Recording size changed during download.")
                            expected_total = int(tot_hdr)
                            sha_hdr = resp.headers.get("X-Content-SHA256")
                            if not sha_hdr or len(sha_hdr.strip()) != 64:
                                raise ValueError("Missing or invalid recording checksum.")
                            if expected_sha256 and expected_sha256 != sha_hdr.strip().lower():
                                raise ValueError("Recording checksum changed during download.")
                            expected_sha256 = sha_hdr.strip().lower()
                            if resp.status_code == 206:
                                prefix = f"bytes {offset}-"
                                content_range = resp.headers.get("Content-Range", "")
                                if not content_range.startswith(prefix) or not content_range.endswith(f"/{expected_total}"):
                                    raise ValueError("Invalid recording range.")
                                end = int(content_range[len(prefix):].split("/")[0])
                                if not offset <= end <= min(req_end, expected_total - 1):
                                    raise ValueError("Unexpected recording range end.")
                            elif offset:
                                raise ValueError("Server ignored resume offset.")
                            else:
                                end = expected_total - 1

                            for data in resp.iter_bytes(chunk_size=256 * 1024):
                                if not data:
                                    continue
                                if offset + len(data) > end + 1:
                                    raise ValueError("Recording exceeds advertised range.")
                                fh.write(data)
                                hasher.update(data)
                                offset += len(data)

                            if offset != end + 1:
                                raise httpx.ReadError("Incomplete recording range.")
                        chunk_ok = True
                        break
                    except httpx.HTTPError as exc:
                        if offset > req_end or offset == expected_total:
                            chunk_ok = True
                            break
                        last_err = exc
                        if attempt >= max_retries_per_chunk:
                            break
                        sleep_fn(min(8.0, 0.5 * (2 ** attempt)))

                if not chunk_ok:
                    raise last_err or RuntimeError(f"Range download stalled at byte {offset}.")

        if expected_total is not None and offset != expected_total:
            raise ValueError(f"Recording size mismatch: expected {expected_total} bytes, got {offset}.")
        if expected_sha256:
            actual_sha256 = hasher.hexdigest().lower()
            if actual_sha256 != expected_sha256:
                raise ValueError(
                    f"Recording checksum mismatch: expected {expected_sha256}, got {actual_sha256}."
                )
        return dest
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    finally:
        if own_client:
            client.close()


def _upload_artifact_for_job(
    job_id: str,
    session_id: str,
    kind: str,
    file_path: Path,
    *,
    max_retries: int = 3,
    client_override: Optional[httpx.Client] = None,
    sleep_fn=time.sleep,
) -> dict:
    """Upload a derived artifact (audio/reports) to AppSail with retry and exponential backoff."""
    base_url = (getattr(settings, "WORKER_API_BASE_URL", "") or "").strip().rstrip("/")
    if not base_url:
        return {"status": "skipped_local"}

    token = mint_worker_token(job_id=job_id, session_id=session_id)
    url = f"{base_url}/api/worker/artifacts/{session_id}/{kind}"
    own_client = client_override is None
    client = client_override or httpx.Client(timeout=25.0)
    last_err: Optional[Exception] = None
    try:
        for attempt in range(max_retries + 1):
            try:
                with open(file_path, "rb") as fh:
                    resp = client.put(
                        url,
                        headers={"X-Worker-Token": token, "X-Job-Id": job_id},
                        files={"file": (file_path.name, fh, "application/octet-stream")},
                    )
                if resp.status_code in (200, 201):
                    return resp.json()
                raise httpx.HTTPStatusError(
                    f"Artifact upload HTTP {resp.status_code}",
                    request=resp.request,
                    response=resp,
                )
            except Exception as exc:
                last_err = exc
                if attempt >= max_retries:
                    break
                sleep_fn(min(8.0, 0.5 * (2 ** attempt)))
        raise last_err or RuntimeError(f"Failed to upload artifact '{kind}' for {session_id}.")
    finally:
        if own_client:
            client.close()


def process_claimed_job(job_id: str, session_id: Optional[str], *, worker_id: str, kind: str = "FULL_ANALYSIS") -> None:
    """Execute one claimed processing job idempotently and update DB status/duration."""
    started = time.monotonic()
    if kind == "MARKET_INGEST":
        from backend.app.services.market_service import ingest_market_jobs
        try:
            with SessionLocal() as mdb:
                update_job_progress(mdb, job_id, stage="Ingesting real job postings")
                result = ingest_market_jobs(mdb)
                outcomes = {source["status"] for source in result.get("sources", [])}
                if "FAILED" in outcomes and "SUCCESS" not in outcomes:
                    raise RuntimeError("All enabled job sources failed")
                duration = time.monotonic() - started
                complete_job(mdb, job_id, duration_seconds=duration)
            logger.info("Worker %s completed MARKET_INGEST job %s in %.2fs: %s", worker_id, job_id, duration, result.get("total_inserted", 0))
        except Exception as exc:
            logger.exception("Worker %s failed MARKET_INGEST job %s: %s", worker_id, job_id, exc)
            with SessionLocal() as fdb:
                fail_job(fdb, job_id, f"{type(exc).__name__}: {exc}")
        return

    from backend.app.services.analysis_service import analysis_service
    from backend.app.services.llm_budget import LLMQuotaTransientError
    if not session_id:
        with SessionLocal() as fdb:
            fail_job(fdb, job_id, "ValueError: FULL_ANALYSIS job missing session_id")
        return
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
                defer_on_rate_limit=True,
            )
        )
        duration = time.monotonic() - started
        with SessionLocal() as cdb:
            complete_job(cdb, job_id, duration_seconds=duration)
        logger.info("Worker %s completed job %s (session=%s) in %.2fs", worker_id, job_id, session_id, duration)
    except LLMQuotaTransientError as q_exc:
        with SessionLocal() as fdb:
            _deferred_job, ceiling_hit = defer_job_for_quota(
                fdb,
                job_id,
                delay_seconds=q_exc.retry_after_seconds,
                reason=q_exc.reason,
            )
        if ceiling_hit:
            fallback_reason = f"LLM scoring capacity ceiling reached ({q_exc.reason}); fell back to algorithmic scoring"
            logger.warning("Worker %s job %s hit quota deferral ceiling; running Layer-3 fallback.", worker_id, job_id)
            asyncio.run(
                analysis_service.run_analysis(
                    session_id,
                    video_path_override=video_path,
                    progress_hook=_progress_hook,
                    defer_on_rate_limit=False,
                    force_fallback_scoring=True,
                    fallback_reason=fallback_reason,
                )
            )
            from backend.app.services.llm_budget import increment_shared_metric
            duration = time.monotonic() - started
            with SessionLocal() as cdb:
                increment_shared_metric(cdb, "llm_quota_ceiling_fallback_total")
                complete_job(cdb, job_id, duration_seconds=duration)
        else:
            logger.info(
                "Worker %s deferring job %s (session=%s) for %ds due to LLM rate limit (%s)",
                worker_id,
                job_id,
                session_id,
                q_exc.retry_after_seconds,
                q_exc.reason,
            )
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

    def _run_job_wrapper(self, job_id: str, session_id: Optional[str], kind: str = "FULL_ANALYSIS") -> None:
        with self._active_lock:
            self._active_job_ids.add(job_id)
        try:
            process_claimed_job(job_id, session_id, worker_id=self.worker_id, kind=kind)
        finally:
            with self._active_lock:
                self._active_job_ids.discard(job_id)

    def run_forever(self) -> None:
        logger.info("Starting PLUTO worker %s (concurrency=%d)", self.worker_id, self.concurrency)
        if settings.ENVIRONMENT in {"staging", "production"}:
            from backend.app.db.bootstrap import require_current_schema
            require_current_schema()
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
        last_ingest_check = 0.0

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            while not self._stop_event.is_set():
                if time.monotonic() - last_reconcile >= 60.0:
                    last_reconcile = time.monotonic()
                    try:
                        with SessionLocal() as rdb:
                            reconcile_stuck_jobs(rdb)
                    except Exception as exc:
                        logger.warning("Periodic reconcile error: %s", exc)

                if getattr(settings, "MARKET_INGEST_ENABLED", True) and (time.monotonic() - last_ingest_check >= 300.0):
                    last_ingest_check = time.monotonic()
                    try:
                        import datetime
                        from backend.app.db.models import IngestionRun
                        from backend.app.services.durable_job_queue import enqueue_market_ingest_job
                        interval_h = int(getattr(settings, "MARKET_INGEST_INTERVAL_HOURS", 6))
                        cutoff = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(hours=interval_h)
                        with SessionLocal() as idb:
                            recent = (
                                idb.query(IngestionRun)
                                .filter(IngestionRun.finished_at >= cutoff)
                                .first()
                            )
                            if recent is None:
                                enqueue_market_ingest_job(idb, payload={"trigger": "worker_schedule"})
                    except Exception as exc:
                        logger.warning("Periodic market ingest schedule check error: %s", exc)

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

                pool.submit(self._run_job_wrapper, claimed.id, claimed.session_id, claimed.kind or "FULL_ANALYSIS")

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
