"""Authenticated worker-only streaming endpoints with HTTP Range resume & SHA-256 checksums.

Security & reliability:
- Requires short-lived HMAC `X-Worker-Token` signed with separate `WORKER_API_TOKEN_SECRET`.
- Cross-checks DB `processing_jobs` so `token.jid` MUST match an active `RUNNING` job for `sid`
  (blocks replay of completed/failed/wrong-job tokens).
- Rate-limited per session.
- Supports HTTP `Range: bytes=start-end` (`206 Partial Content`, capped at 10 MB per response)
  so recordings up to 200 MB transfer reliably within Zoho AppSail's strict 30 s HTTP limit.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.database import get_db
from backend.app.db.models import InterviewSession, ProcessingJob
from backend.app.services.security_service import enforce_rate_limit
from backend.app.services.storage_service import storage_service, stream_upload_to_tempfile
from backend.app.services.worker_auth import verify_worker_token

router = APIRouter(prefix="/api/worker", tags=["Worker Media"])

_ALLOWED_ARTIFACT_KINDS = {"audio": 50 * 1024 * 1024, "reports": 15 * 1024 * 1024}
_MAX_RANGE_RESPONSE_BYTES = 10 * 1024 * 1024  # Keeps every AppSail request safely under 30 s timeout
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _require_active_worker_token(
    sid: str,
    db: Session,
    x_worker_token: str,
    x_job_id: Optional[str] = None,
) -> dict:
    try:
        payload = verify_worker_token(
            x_worker_token,
            expected_session_id=sid,
            expected_job_id=x_job_id or None,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    # Replay protection: token's jid MUST be an active RUNNING job belonging to this exact session
    job = (
        db.query(ProcessingJob)
        .filter(
            ProcessingJob.id == payload["jid"],
            ProcessingJob.session_id == sid,
            ProcessingJob.status == "RUNNING",
        )
        .first()
    )
    if job is None:
        raise HTTPException(status_code=401, detail="Worker token does not match an active RUNNING job for this session.")

    enforce_rate_limit(f"worker_media:{sid}", limit=120, window_seconds=300)
    return payload


def _parse_range_header(range_header: str, file_size: int) -> tuple[int, int]:
    match = _RANGE_RE.match(range_header.strip())
    if not match:
        raise HTTPException(status_code=416, detail="Malformed Range header.")
    start_s, end_s = match.groups()
    if start_s == "" and end_s == "":
        raise HTTPException(status_code=416, detail="Empty Range header.")
    if start_s == "":
        length = int(end_s)
        start = max(0, file_size - length)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
    if start < 0 or start >= file_size or end < start:
        raise HTTPException(
            status_code=416,
            detail="Requested Range Not Satisfiable.",
            headers={"Content-Range": f"bytes */{file_size}"},
        )
    end = min(end, file_size - 1, start + _MAX_RANGE_RESPONSE_BYTES - 1)
    return start, end


@router.get("/recordings/{sid}")
def worker_download_recording(
    sid: str,
    x_worker_token: str = Header(default=""),
    x_job_id: Optional[str] = Header(default=None),
    range_hdr: Optional[str] = Header(default=None, alias="Range"),
    db: Session = Depends(get_db),
):
    """Stream recorded session video (supports HTTP Range 206 resume + SHA-256 checksum header)."""
    _require_active_worker_token(sid, db, x_worker_token, x_job_id)

    session = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
    if session is None or not session.video_filename:
        raise HTTPException(status_code=404, detail="Recording not found.")
    file_path = storage_service.get_file_path("recordings", session.video_filename)
    if file_path is None or not file_path.exists():
        raise HTTPException(status_code=404, detail="Recording object missing.")

    total_size = file_path.stat().st_size
    sha256_hex = _file_sha256(file_path)

    if range_hdr:
        start, end = _parse_range_header(range_hdr, total_size)
        status_code = 206
    else:
        start = 0
        end = min(total_size - 1, _MAX_RANGE_RESPONSE_BYTES - 1) if total_size > 0 else 0
        status_code = 206 if total_size > _MAX_RANGE_RESPONSE_BYTES else 200

    content_len = (end - start + 1) if total_size > 0 else 0
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Range": f"bytes {start}-{end}/{total_size}",
        "Content-Length": str(content_len),
        "X-Content-Length-Total": str(total_size),
        "X-Content-SHA256": sha256_hex,
    }

    def _range_iter():
        remaining = content_len
        with open(file_path, "rb") as fh:
            fh.seek(start)
            while remaining > 0:
                chunk = fh.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(_range_iter(), status_code=status_code, media_type="video/webm", headers=headers)


@router.put("/artifacts/{sid}/{kind}")
async def worker_upload_artifact(
    sid: str,
    kind: str,
    file: UploadFile = File(...),
    x_worker_token: str = Header(default=""),
    x_job_id: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Stream worker-generated artifact (audio/report PDF) into Stratus with size cap."""
    _require_active_worker_token(sid, db, x_worker_token, x_job_id)
    if kind not in _ALLOWED_ARTIFACT_KINDS:
        raise HTTPException(status_code=400, detail=f"Unsupported artifact kind '{kind}'.")
    session = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")

    max_bytes = _ALLOWED_ARTIFACT_KINDS[kind]
    storage_service.check_free_disk_for_upload(max_bytes)
    suffix = ".pdf" if kind == "reports" else ".wav"
    temp_path, size_bytes = await stream_upload_to_tempfile(
        file,
        max_bytes=max_bytes,
        chunk_bytes=int(settings.UPLOAD_CHUNK_BYTES),
        suffix=suffix,
    )
    filename = f"{sid}_{kind}{suffix}"
    try:
        stored_ref = storage_service.save_file_from_path(kind, filename, temp_path)
    finally:
        temp_path.unlink(missing_ok=True)
    return {"status": "uploaded", "session_id": sid, "kind": kind, "stored_ref": stored_ref, "size_bytes": size_bytes}
