"""Short-lived HMAC-signed worker tokens using a dedicated secret SEPARATE from SECRET_KEY.

Security properties:
- Separate signing secret (`WORKER_API_TOKEN_SECRET`); NEVER derived from or equal to `SECRET_KEY`.
- Supports zero-downtime rotation via optional `WORKER_API_TOKEN_SECRET_PREVIOUS`.
- Scoped strictly to `(job_id, session_id)` with `typ: "worker"`, unique `jti`, `iat`, `exp`.
- Explicit clock-skew tolerance (`CLOCK_SKEW_SECONDS = 30`).
- Completely incompatible with user JWT Bearer auth (cannot be accepted on non-worker routes).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from typing import Any, Dict, List, Optional

from backend.app.config import settings

CLOCK_SKEW_SECONDS = 30
# Dedicated ephemeral secret for local dev/tests ONLY (never derived from SECRET_KEY).
_EPHEMERAL_WORKER_SECRET: bytes = secrets.token_bytes(32)


def _active_signing_secret() -> bytes:
    explicit = (getattr(settings, "WORKER_API_TOKEN_SECRET", "") or "").strip()
    user_jwt_secret = (getattr(settings, "SECRET_KEY", "") or "").strip()
    env_name = (getattr(settings, "ENVIRONMENT", "") or "").strip().lower()

    if explicit:
        if user_jwt_secret and hmac.compare_digest(explicit.encode("utf-8"), user_jwt_secret.encode("utf-8")):
            raise RuntimeError("WORKER_API_TOKEN_SECRET must be separate from SECRET_KEY.")
        return explicit.encode("utf-8")

    if env_name in ("staging", "production"):
        raise RuntimeError("WORKER_API_TOKEN_SECRET must be configured in staging/production (separate from SECRET_KEY).")

    return _EPHEMERAL_WORKER_SECRET


def _verification_secrets() -> List[bytes]:
    secrets_list = [_active_signing_secret()]
    prev = (getattr(settings, "WORKER_API_TOKEN_SECRET_PREVIOUS", "") or "").strip()
    if prev:
        secrets_list.append(prev.encode("utf-8"))
    return secrets_list


def mint_worker_token(*, job_id: str, session_id: str, ttl_seconds: Optional[int] = None) -> str:
    """Create a short-lived HMAC-SHA256 token scoped strictly to one (job_id, session_id)."""
    if not job_id or not session_id:
        raise ValueError("job_id and session_id are required to mint a worker token.")
    now = int(time.time())
    ttl = int(ttl_seconds if ttl_seconds is not None else settings.WORKER_TOKEN_TTL_SECONDS)
    payload = {
        "typ": "worker",
        "jti": uuid.uuid4().hex,
        "jid": job_id,
        "sid": session_id,
        "iat": now,
        "exp": now + max(60, ttl),
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_active_signing_secret(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def verify_worker_token(
    token: Optional[str],
    *,
    expected_session_id: str,
    expected_job_id: Optional[str] = None,
    clock_skew_seconds: int = CLOCK_SKEW_SECONDS,
) -> Dict[str, Any]:
    """Verify HMAC signature (with rotation support), type, clock skew, expiry, session, and job scope."""
    if not token or "." not in token:
        raise ValueError("Missing or malformed worker token.")
    raw, sig = token.rsplit(".", 1)

    matched = False
    for sec in _verification_secrets():
        expected_sig = hmac.new(sec, raw.encode("ascii"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, expected_sig):
            matched = True
            break
    if not matched:
        raise ValueError("Invalid worker token signature.")

    try:
        payload = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Corrupted worker token payload.") from exc

    if payload.get("typ") != "worker":
        raise ValueError("Invalid token type for worker endpoint.")
    if not payload.get("jid") or not payload.get("sid") or not payload.get("jti"):
        raise ValueError("Missing required worker token claims.")

    now = int(time.time())
    iat = int(payload.get("iat", 0))
    exp = int(payload.get("exp", 0))
    skew = max(0, int(clock_skew_seconds))

    if iat > now + skew:
        raise ValueError("Worker token issued in the future beyond clock skew tolerance.")
    if exp + skew < now:
        raise ValueError("Worker token expired.")
    if payload.get("sid") != expected_session_id:
        raise ValueError("Worker token session scope mismatch.")
    if expected_job_id is not None and payload.get("jid") != expected_job_id:
        raise ValueError("Worker token job scope mismatch.")

    return payload
