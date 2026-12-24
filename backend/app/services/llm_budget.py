"""Shared DB-backed LLM quota accounting and cross-process runtime metrics (Step 3 / Option B).

Survives restarts and stays consistent across AppSail web and dedicated worker processes.
Uses atomic SQL upsert (`ON CONFLICT DO UPDATE`) so concurrent increments never race or drop counts.
"""
from __future__ import annotations

import datetime
import logging
import math
import uuid
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.models import LLMUsageLog, ProviderRuntimeMetric
from backend.app.services.interview_cap import get_ist_date_str

logger = logging.getLogger("pluto.llm_budget")


class LLMQuotaTransientError(RuntimeError):
    """Raised when a per-minute LLM quota (RPM/TPM) is reached and the job should be deferred."""

    def __init__(self, message: str, *, reason: str, retry_after_seconds: int = 60, provider: str = "groq") -> None:
        super().__init__(message)
        self.reason = reason
        self.retry_after_seconds = max(5, min(120, int(retry_after_seconds)))
        self.provider = provider


def compute_quota_retry_delay_seconds(
    db: Optional[Session],
    provider: str = "groq",
    est_tokens: int = 0,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> int:
    """Compute how many seconds to wait before retrying after a per-minute RPM/TPM block."""
    if db is None:
        return 60
    now = _utcnow_naive(now_utc)
    one_min_ago = now - datetime.timedelta(seconds=60)
    prov = (provider or "groq").strip().lower()
    rpm_limit = int(getattr(settings, "GROQ_FREE_RPM_LIMIT", 10)) if prov == "groq" else 0
    tpm_limit = int(getattr(settings, "GROQ_FREE_TPM_LIMIT", 8000)) if prov == "groq" else 0
    try:
        rows = (
            db.query(LLMUsageLog.created_at, LLMUsageLog.request_count, LLMUsageLog.input_tokens, LLMUsageLog.output_tokens)
            .filter(
                LLMUsageLog.provider == prov,
                LLMUsageLog.created_at >= one_min_ago,
                LLMUsageLog.status == "ok",
            )
            .order_by(LLMUsageLog.created_at.asc())
            .all()
        )
        if not rows:
            return 60
        rem_rpm = sum(int(r[1] or 0) for r in rows)
        rem_tpm = sum(int(r[2] or 0) + int(r[3] or 0) for r in rows)
        for created_at, req_cnt, in_tok, out_tok in rows:
            rem_rpm -= int(req_cnt or 0)
            rem_tpm -= int(in_tok or 0) + int(out_tok or 0)
            rpm_ok = (rpm_limit <= 0) or (rem_rpm + 1 <= rpm_limit)
            tpm_ok = (tpm_limit <= 0) or (rem_tpm + max(0, int(est_tokens)) <= tpm_limit)
            if rpm_ok and tpm_ok:
                age_sec = (now - _utcnow_naive(created_at)).total_seconds()
                wait_sec = int(math.ceil(max(0.0, 60.0 - age_sec))) + 2
                return max(5, min(65, wait_sec))
        oldest = _utcnow_naive(rows[0][0])
        age_sec = (now - oldest).total_seconds()
        wait_sec = int(math.ceil(max(0.0, 60.0 - age_sec))) + 2
        return max(5, min(65, wait_sec))
    except Exception:
        return 60


def _utcnow_naive(now_utc: Optional[datetime.datetime] = None) -> datetime.datetime:
    if now_utc is None:
        return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if now_utc.tzinfo is not None:
        return now_utc.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return now_utc


def estimate_tokens(text_value: str) -> int:
    """Estimate token count conservatively (~4 chars/token for English/JSON)."""
    s = (text_value or "").strip()
    if not s:
        return 0
    return max(1, int(math.ceil(len(s) / 4.0)))


def parse_llm_provider_order(raw: Optional[str] = None) -> List[str]:
    """Parse LLM_PROVIDER_ORDER env safely (default: 'groq' until QuickML balance is confirmed)."""
    value = raw if raw is not None else getattr(settings, "LLM_PROVIDER_ORDER", "groq")
    seen = set()
    ordered: List[str] = []
    for part in str(value or "").split(","):
        norm = part.strip().lower()
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    return ordered or ["groq"]


def increment_shared_metric(
    db: Session,
    metric_key: str,
    delta: int = 1,
    *,
    commit: bool = True,
) -> Optional[int]:
    """Atomically increment a shared DB-backed counter (works on PostgreSQL and SQLite)."""
    key = (metric_key or "").strip()[:96]
    if not key:
        return None
    step = int(delta)
    now = _utcnow_naive()
    dialect = (db.bind.dialect.name if db.bind is not None else "sqlite").lower()
    now_param: Any = now.isoformat(sep=" ") if dialect == "sqlite" else now
    try:
        db.execute(
            text(
                """
                INSERT INTO provider_runtime_metrics (metric_key, value, updated_at)
                VALUES (:k, :d, :now)
                ON CONFLICT (metric_key) DO UPDATE SET
                    value = provider_runtime_metrics.value + :d,
                    updated_at = :now
                """
            ),
            {"k": key, "d": step, "now": now_param},
        )
        if commit:
            db.commit()
        val = db.query(ProviderRuntimeMetric.value).filter(ProviderRuntimeMetric.metric_key == key).scalar()
        return int(val or 0)
    except Exception as exc:
        logger.warning("Failed to increment shared metric '%s': %s", key, exc)
        if commit:
            try:
                db.rollback()
            except Exception:
                pass
        return None


def get_shared_metrics(db: Session) -> Dict[str, int]:
    """Return all shared cross-process counters persisted in provider_runtime_metrics."""
    try:
        rows = db.query(ProviderRuntimeMetric.metric_key, ProviderRuntimeMetric.value).all()
        return {str(k): int(v or 0) for k, v in rows}
    except Exception as exc:
        logger.warning("Failed to read shared metrics: %s", exc)
        return {}


def record_llm_usage(
    db: Session,
    *,
    provider: str,
    model: Optional[str] = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    request_count: int = 1,
    status: str = "ok",
    session_id: Optional[str] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[LLMUsageLog]:
    """Persist one org-wide LLM usage log row for shared RPM/RPD/TPM/TPD accounting."""
    now = _utcnow_naive(now_utc)
    try:
        row = LLMUsageLog(
            id=f"llmu_{uuid.uuid4().hex[:16]}",
            session_id=session_id,
            provider=(provider or "unknown").strip().lower(),
            model=(model or "")[:80] or None,
            usage_date_ist=get_ist_date_str(now),
            request_count=max(0, int(request_count)),
            input_tokens=max(0, int(input_tokens)),
            output_tokens=max(0, int(output_tokens)),
            status=(status or "ok")[:24],
            created_at=now,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row
    except Exception as exc:
        logger.warning("Failed to persist LLM usage log: %s", exc)
        try:
            db.rollback()
        except Exception:
            pass
        return None


def get_llm_quota_snapshot(
    db: Session,
    *,
    provider: str = "groq",
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Compute org-wide LLM RPM/RPD/TPM/TPD usage from shared DB rows."""
    now = _utcnow_naive(now_utc)
    one_min_ago = now - datetime.timedelta(seconds=60)
    today_ist = get_ist_date_str(now)
    prov = (provider or "groq").strip().lower()

    counted_statuses = ("ok",)

    day_row = (
        db.query(
            func.coalesce(func.sum(LLMUsageLog.request_count), 0),
            func.coalesce(func.sum(LLMUsageLog.input_tokens + LLMUsageLog.output_tokens), 0),
            func.coalesce(func.sum(LLMUsageLog.input_tokens), 0),
            func.coalesce(func.sum(LLMUsageLog.output_tokens), 0),
        )
        .filter(
            LLMUsageLog.provider == prov,
            LLMUsageLog.usage_date_ist == today_ist,
            LLMUsageLog.status.in_(counted_statuses),
        )
        .first()
    )
    min_row = (
        db.query(
            func.coalesce(func.sum(LLMUsageLog.request_count), 0),
            func.coalesce(func.sum(LLMUsageLog.input_tokens + LLMUsageLog.output_tokens), 0),
        )
        .filter(
            LLMUsageLog.provider == prov,
            LLMUsageLog.created_at >= one_min_ago,
            LLMUsageLog.status.in_(counted_statuses),
        )
        .first()
    )

    rpd_used = int(day_row[0] or 0) if day_row else 0
    tpd_used = int(day_row[1] or 0) if day_row else 0
    in_tok_today = int(day_row[2] or 0) if day_row else 0
    out_tok_today = int(day_row[3] or 0) if day_row else 0
    rpm_used = int(min_row[0] or 0) if min_row else 0
    tpm_used = int(min_row[1] or 0) if min_row else 0

    rpm_limit = int(getattr(settings, "GROQ_FREE_RPM_LIMIT", 10)) if prov == "groq" else 0
    rpd_limit = int(getattr(settings, "GROQ_FREE_RPD_LIMIT", 100)) if prov == "groq" else 0
    tpm_limit = int(getattr(settings, "GROQ_FREE_TPM_LIMIT", 8000)) if prov == "groq" else 0
    tpd_limit = int(getattr(settings, "GROQ_FREE_TPD_LIMIT", 200000)) if prov == "groq" else 0

    alerts: List[str] = []
    if rpd_limit > 0:
        if rpd_used >= rpd_limit:
            alerts.append(f"{prov} daily request quota exhausted ({rpd_used}/{rpd_limit} RPD).")
        elif rpd_used >= int(0.8 * rpd_limit):
            alerts.append(f"{prov} daily request quota >= 80% ({rpd_used}/{rpd_limit} RPD).")
    if tpd_limit > 0:
        if tpd_used >= tpd_limit:
            alerts.append(f"{prov} daily token quota exhausted ({tpd_used}/{tpd_limit} TPD).")
        elif tpd_used >= int(0.8 * tpd_limit):
            alerts.append(f"{prov} daily token quota >= 80% ({tpd_used}/{tpd_limit} TPD).")

    return {
        "provider": prov,
        "today_ist": today_ist,
        "rpm_used": rpm_used,
        "rpm_limit": rpm_limit,
        "rpd_used": rpd_used,
        "rpd_limit": rpd_limit,
        "tpm_used": tpm_used,
        "tpm_limit": tpm_limit,
        "tpd_used": tpd_used,
        "tpd_limit": tpd_limit,
        "input_tokens_today": in_tok_today,
        "output_tokens_today": out_tok_today,
        "alerts": alerts,
    }


def check_llm_quota_available(
    db: Optional[Session],
    provider: str,
    est_input_tokens: int,
    est_output_tokens: int = 350,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Tuple[bool, Optional[str]]:
    """Fail-closed check ensuring org-wide free-tier RPM/RPD/TPM/TPD limits aren't exceeded."""
    prov = (provider or "groq").strip().lower()
    if db is None or prov != "groq":
        return True, None
    try:
        snap = get_llm_quota_snapshot(db, provider=prov, now_utc=now_utc)
    except Exception as exc:
        logger.warning("LLM quota check error (failing closed to fallback): %s", exc)
        return False, "quota_check_error"

    est_total = max(0, int(est_input_tokens)) + max(0, int(est_output_tokens))
    if snap["rpd_limit"] > 0 and snap["rpd_used"] + 1 > snap["rpd_limit"]:
        return False, "rpd_exhausted"
    if snap["tpd_limit"] > 0 and snap["tpd_used"] + est_total > snap["tpd_limit"]:
        return False, "tpd_exhausted"
    if snap["rpm_limit"] > 0 and snap["rpm_used"] + 1 > snap["rpm_limit"]:
        return False, "rpm_limit"
    if snap["tpm_limit"] > 0 and snap["tpm_used"] + est_total > snap["tpm_limit"]:
        return False, "tpm_limit"
    return True, None
