"""ASR usage tracking and Deepgram budget guard service."""
from __future__ import annotations

import datetime
import logging
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.models import ASRUsageLog
from backend.app.services.interview_cap import get_ist_date_str

logger = logging.getLogger("pluto.asr_budget")


def estimate_asr_cost_usd(provider: str, audio_seconds: float) -> float:
    """Estimate cost in USD for a transcription call."""
    if audio_seconds <= 0:
        return 0.0
    p = (provider or "").strip().lower()
    if p == "deepgram":
        price_per_min = float(getattr(settings, "DEEPGRAM_PRICE_PER_MIN", 0.0043))
        return round((audio_seconds / 60.0) * price_per_min, 6)
    return 0.0


def record_asr_usage(
    db: Session,
    *,
    provider: str,
    audio_seconds: float,
    session_id: Optional[str] = None,
    model: Optional[str] = None,
    status: str = "ok",
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[ASRUsageLog]:
    """Persist one ASR usage row for per-session & per-day budget accounting."""
    try:
        secs = max(0.0, float(audio_seconds or 0.0))
        cost = estimate_asr_cost_usd(provider, secs) if status == "ok" else 0.0
        now_naive = (
            now_utc.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            if now_utc and now_utc.tzinfo
            else (now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
        )
        row = ASRUsageLog(
            id=f"asru_{uuid.uuid4().hex[:16]}",
            session_id=session_id,
            provider=(provider or "unknown").strip().lower(),
            model=model,
            usage_date_ist=get_ist_date_str(now_utc),
            audio_seconds=round(secs, 3),
            estimated_cost_usd=cost,
            status=status,
            created_at=now_naive,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row
    except Exception as exc:
        logger.warning("Failed to record ASR usage log: %s", type(exc).__name__)
        try:
            db.rollback()
        except Exception:
            pass
        return None


def reserve_deepgram(db: Optional[Session], seconds: float, session_id: Optional[str]) -> Optional[str]:
    """Reserve estimated credit before sending audio, using the dedicated ASR session."""
    cost = estimate_asr_cost_usd("deepgram", seconds)
    if db is None or cost <= 0 or cost > settings.DEEPGRAM_BUDGET_USD:
        return None
    reservation_id = f"asru_{uuid.uuid4().hex[:16]}"
    try:
        if db.get_bind().dialect.name == "postgresql":
            # Serialize this short transaction only. No lock spans an HTTP call.
            db.execute(text("SELECT pg_advisory_xact_lock(73491008)"))
        db.add(ASRUsageLog(
            id=reservation_id, session_id=session_id, provider="deepgram",
            model=settings.DEEPGRAM_MODEL, usage_date_ist=get_ist_date_str(),
            audio_seconds=seconds, estimated_cost_usd=cost, status="reserved",
        ))
        db.flush()  # Acquires SQLite's writer lock before checking the total.
        total = db.query(func.sum(ASRUsageLog.estimated_cost_usd)).filter(
            ASRUsageLog.provider == "deepgram",
            ASRUsageLog.status.in_(("ok", "reserved")),
        ).scalar()
        if total is None or round(total, 6) > settings.DEEPGRAM_BUDGET_USD:
            db.rollback()
            return None
        db.commit()
        return reservation_id
    except Exception as exc:
        db.rollback()
        logger.warning("Deepgram reservation unavailable: %s", type(exc).__name__)
        return None


def finish_reservation(db: Session, reservation_id: str, *, rejected: bool = False) -> None:
    """Leave the reservation counted if the provider outcome cannot be reconciled."""
    try:
        row = db.get(ASRUsageLog, reservation_id)
        if row is None:
            raise RuntimeError("Missing ASR reservation")
        row.status = "fallback" if rejected else "ok"
        if rejected:
            row.estimated_cost_usd = 0.0
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Failed to settle Deepgram reservation: %s", type(exc).__name__)


def get_deepgram_budget_snapshot(db: Session, *, now_utc: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """Compute cumulative & today IST Deepgram spend against DEEPGRAM_BUDGET_USD."""
    budget = float(getattr(settings, "DEEPGRAM_BUDGET_USD", 200.0) or 0.0)
    warn1 = float(getattr(settings, "DEEPGRAM_WARN_PCT_1", 50.0))
    warn2 = float(getattr(settings, "DEEPGRAM_WARN_PCT_2", 80.0))
    today_ist = get_ist_date_str(now_utc)

    total_row = (
        db.query(
            func.coalesce(func.sum(ASRUsageLog.estimated_cost_usd), 0.0),
            func.coalesce(func.sum(ASRUsageLog.audio_seconds), 0.0),
            func.count(ASRUsageLog.id),
        )
        .filter(ASRUsageLog.provider == "deepgram", ASRUsageLog.status.in_(("ok", "reserved")))
        .first()
    )
    today_row = (
        db.query(
            func.coalesce(func.sum(ASRUsageLog.estimated_cost_usd), 0.0),
            func.coalesce(func.sum(ASRUsageLog.audio_seconds), 0.0),
        )
        .filter(
            ASRUsageLog.provider == "deepgram",
            ASRUsageLog.status.in_(("ok", "reserved")),
            ASRUsageLog.usage_date_ist == today_ist,
        )
        .first()
    )

    spend_usd = round(float(total_row[0] or 0.0), 4) if total_row else 0.0
    total_sec = float(total_row[1] or 0.0) if total_row else 0.0
    total_calls = int(total_row[2] or 0) if total_row else 0
    today_spend_usd = round(float(today_row[0] or 0.0), 4) if today_row else 0.0
    today_sec = float(today_row[1] or 0.0) if today_row else 0.0

    pct = round((spend_usd / budget) * 100.0, 2) if budget > 0 else 100.0
    warn_50 = pct >= warn1
    warn_80 = pct >= warn2
    exhausted = (budget <= 0) or (spend_usd >= budget)

    alerts: List[str] = []
    if exhausted:
        alerts.append(f"Deepgram budget exhausted (${spend_usd:.2f} / ${budget:.2f}) — auto-switched to faster_whisper.")
    elif warn_80:
        alerts.append(f"Deepgram budget at {pct:.1f}% (>= {warn2:.0f}% threshold).")
    elif warn_50:
        alerts.append(f"Deepgram budget at {pct:.1f}% (>= {warn1:.0f}% threshold).")

    return {
        "provider": "deepgram",
        "pending_reservations": db.query(ASRUsageLog).filter_by(provider="deepgram", status="reserved").count(),
        "price_per_min_usd": float(getattr(settings, "DEEPGRAM_PRICE_PER_MIN", 0.0043)),
        "budget_usd": budget,
        "spend_usd": spend_usd,
        "remaining_usd": round(max(0.0, budget - spend_usd), 4),
        "pct_used": pct,
        "total_minutes": round(total_sec / 60.0, 2),
        "total_calls": total_calls,
        "today_ist": today_ist,
        "today_spend_usd": today_spend_usd,
        "today_minutes": round(today_sec / 60.0, 2),
        "warn_50": warn_50,
        "warn_80": warn_80,
        "exhausted": exhausted,
        "alerts": alerts,
    }


def is_deepgram_budget_exhausted(db: Optional[Session]) -> bool:
    """Fast check returning True if cumulative Deepgram spend has hit DEEPGRAM_BUDGET_USD."""
    budget = float(getattr(settings, "DEEPGRAM_BUDGET_USD", 200.0) or 0.0)
    if budget <= 0:
        return True
    if db is None:
        return True
    try:
        total_spend = (
            db.query(func.coalesce(func.sum(ASRUsageLog.estimated_cost_usd), 0.0))
            .filter(ASRUsageLog.provider == "deepgram", ASRUsageLog.status.in_(("ok", "reserved")))
            .scalar()
        )
        return float(total_spend or 0.0) >= budget
    except Exception as exc:
        db.rollback()
        logger.warning("Deepgram accounting unavailable: %s", type(exc).__name__)
        return True
