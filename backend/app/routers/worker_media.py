"""Authenticated worker-only streaming endpoints for recordings & derived artifacts (Amendment 1).

Used by the external processing worker VM so it NEVER needs a long-lived Zoho OAuth refresh
token or S3 credentials for Catalyst Stratus. Every request requires a short-lived HMAC-signed
X-Worker-Token scoped to the exact session_id.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.database import get_db
from backend.app.db.models import InterviewSession
from backend.app.services.storage_service import storage_service, stream_upload_to_tempfile
from backend.app.services.worker_auth import verify_worker_token

router = APIRouter(prefix="/api/worker", tags=["Worker Media"])

_ALLOWED_ARTIFACT_KINDS = {"audio": 50 * 1024 * 1024, "reports": 15 * 1024 * 1024}


def _require_worker_token(sid: str, x_worker_token: str = Header(default="")) -> dict:
    try:
        return verify_worker_token(x_worker_token, expected_session_id=sid)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@router.get("/recordings/{sid}")
def worker_download_recording(
    sid: str,
    x_worker_token: str = Header(default=""),
    db: Session = Depends(get_db),
):
    """Stream recorded session video to an authenticated external worker."""
    _require_worker_token(sid, x_worker_token)
    session = db.query(InterviewSession).filter(InterviewSession.id == sid).first()
    if session is None or not session.video_filename:
        raise HTTPException(status_code=404, detail="Recording not found.")
    file_path = storage_service.get_file_path("recordings", session.video_filename)
    if file_path is None or not file_path.exists():
        raise HTTPException(status_code=404, detail="Recording object missing.")
    return FileResponse(file_path, media_type="video/webm", filename=session.video_filename)


@router.put("/artifacts/{sid}/{kind}")
async def worker_upload_artifact(
    sid: str,
    kind: str,
    file: UploadFile = File(...),
    x_worker_token: str = Header(default=""),
    db: Session = Depends(get_db),
):
    """Stream worker-generated artifact (audio/report PDF) into Stratus with size cap."""
    _require_worker_token(sid, x_worker_token)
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
