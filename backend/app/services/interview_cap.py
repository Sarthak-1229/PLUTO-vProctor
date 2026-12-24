"""Daily per-user interview cap helper with IST midnight reset and admin/allowlist exemptions."""
from __future__ import annotations

import datetime
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.core.errors import AppError
from backend.app.db.models import InterviewSession, User

_EXEMPT_ROLES = {"admin", "super_admin"}


def _get_ist_tz() -> datetime.tzinfo:
    try:
        return ZoneInfo("Asia/Kolkata")
    except ZoneInfoNotFoundError:
        return datetime.timezone(datetime.timedelta(hours=5, minutes=30), name="IST")


def get_ist_day_bounds_utc_naive(now_utc: Optional[datetime.datetime] = None) -> tuple[datetime.datetime, datetime.datetime]:
    """Return (start_of_ist_day, next_ist_midnight) as naive UTC datetimes for DB filtering."""
    ist = _get_ist_tz()
    if now_utc is None:
        now_aware = datetime.datetime.now(datetime.timezone.utc)
    elif now_utc.tzinfo is None:
        now_aware = now_utc.replace(tzinfo=datetime.timezone.utc)
    else:
        now_aware = now_utc.astimezone(datetime.timezone.utc)

    now_ist = now_aware.astimezone(ist)
    start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    next_ist = start_ist + datetime.timedelta(days=1)

    start_utc_naive = start_ist.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    next_utc_naive = next_ist.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return start_utc_naive, next_utc_naive


def get_ist_date_str(now_utc: Optional[datetime.datetime] = None) -> str:
    """Return current YYYY-MM-DD date string in IST (Asia/Kolkata)."""
    ist = _get_ist_tz()
    if now_utc is None:
        now_aware = datetime.datetime.now(datetime.timezone.utc)
    elif now_utc.tzinfo is None:
        now_aware = now_utc.replace(tzinfo=datetime.timezone.utc)
    else:
        now_aware = now_utc.astimezone(datetime.timezone.utc)
    return now_aware.astimezone(ist).strftime("%Y-%m-%d")


def is_user_exempt_from_daily_cap(user: Optional[User]) -> bool:
    """Return True if user is admin, super_admin, or in DAILY_INTERVIEW_CAP_ALLOWLIST."""
    if user is None:
        return True
    role = (getattr(user, "role", "") or "").strip().lower()
    if role in _EXEMPT_ROLES:
        return True
    raw_allowlist = (getattr(settings, "DAILY_INTERVIEW_CAP_ALLOWLIST", "") or "").strip()
    if not raw_allowlist:
        return False
    allowed = {entry.strip().lower() for entry in raw_allowlist.split(",") if entry.strip()}
    user_id = (getattr(user, "id", "") or "").strip().lower()
    user_email = (getattr(user, "email", "") or "").strip().lower()
    return (user_id in allowed) or (user_email in allowed)


def enforce_daily_interview_cap(
    db: Session,
    user: Optional[User],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> None:
    """Raise HTTP 429 if non-exempt user has reached today's IST interview quota."""
    limit = int(getattr(settings, "MAX_INTERVIEWS_PER_USER_PER_DAY", 0) or 0)
    if limit <= 0 or is_user_exempt_from_daily_cap(user):
        return

    start_utc_naive, _next_utc_naive = get_ist_day_bounds_utc_naive(now_utc)
    daily_cnt = (
        db.query(InterviewSession)
        .filter(
            InterviewSession.candidate_user_id == user.id,
            InterviewSession.created_at >= start_utc_naive,
        )
        .count()
    )
    if daily_cnt >= limit:
        raise AppError(
            status_code=429,
            code="daily_interview_limit_reached",
            message=(
                f"You have reached your daily limit of {limit} interviews. "
                "Your quota resets at 12:00 AM IST."
            ),
            details={"limit": limit, "used_today": daily_cnt, "reset_timezone": "Asia/Kolkata"},
        )
