"""Short-lived HMAC-signed worker tokens for authenticated streaming media access on AppSail."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional

from backend.app.config import settings


def _worker_secret() -> bytes:
    explicit = (getattr(settings, "WORKER_API_TOKEN_SECRET", "") or "").strip()
    if explicit:
        return explicit.encode("utf-8")
    return hashlib.sha256(f"pluto-worker:{settings.get_signing_secret()}".encode("utf-8")).digest()


def mint_worker_token(*, job_id: str, session_id: str, ttl_seconds: Optional[int] = None) -> str:
    """Create a short-lived signed token scoped strictly to one (job_id, session_id)."""
    ttl = int(ttl_seconds if ttl_seconds is not None else settings.WORKER_TOKEN_TTL_SECONDS)
    payload = {
        "jid": job_id,
        "sid": session_id,
        "exp": int(time.time()) + max(60, ttl),
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_worker_secret(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def verify_worker_token(token: Optional[str], *, expected_session_id: str) -> Dict[str, Any]:
    """Verify HMAC signature, expiry, and session scope (raises ValueError on any failure)."""
    if not token or "." not in token:
        raise ValueError("Missing or malformed worker token.")
    raw, sig = token.rsplit(".", 1)
    expected_sig = hmac.new(_worker_secret(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise ValueError("Invalid worker token signature.")
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Corrupted worker token payload.") from exc
    if int(payload.get("exp", 0)) < int(time.time()):
        raise ValueError("Worker token expired.")
    if payload.get("sid") != expected_session_id:
        raise ValueError("Worker token session scope mismatch.")
    return payload
