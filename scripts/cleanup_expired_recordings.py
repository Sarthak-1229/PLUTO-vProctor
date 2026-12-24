#!/usr/bin/env python3
"""Delete interview recordings older than RECORDING_RETENTION_DAYS across DB and Stratus/local storage.

Supports --dry-run (default prints what would be purged without deleting anything).
"""
from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import settings  # noqa: E402
from backend.app.db.database import SessionLocal  # noqa: E402
from backend.app.db.models import InterviewSession  # noqa: E402
from backend.app.services.storage_service import storage_service  # noqa: E402


def cleanup_expired_recordings(*, retention_days: int, dry_run: bool = False) -> dict:
    cutoff = (
        datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        - datetime.timedelta(days=max(1, int(retention_days)))
    )
    db = SessionLocal()
    purged_sessions = []
    try:
        stale = (
            db.query(InterviewSession)
            .filter(
                InterviewSession.video_filename.isnot(None),
                InterviewSession.created_at < cutoff,
            )
            .all()
        )
        for sess in stale:
            purged_sessions.append(
                {
                    "session_id": sess.id,
                    "video_filename": sess.video_filename,
                    "created_at": sess.created_at.isoformat() if sess.created_at else None,
                }
            )
            if not dry_run:
                storage_service.delete_file("recordings", sess.video_filename)
                storage_service.delete_prefix(f"recordings/{sess.id}")
                storage_service.delete_prefix(f"upload_parts/{sess.id}")
                storage_service.delete_prefix(f"audio/{sess.id}")
                sess.video_filename = None
        if not dry_run and purged_sessions:
            db.commit()
    finally:
        db.close()

    return {
        "retention_days": retention_days,
        "cutoff": cutoff.isoformat(),
        "dry_run": dry_run,
        "count": len(purged_sessions),
        "sessions": purged_sessions,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Purge expired interview recordings.")
    parser.add_argument("--days", type=int, default=settings.RECORDING_RETENTION_DAYS)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    result = cleanup_expired_recordings(retention_days=args.days, dry_run=args.dry_run)
    print(
        f"Retention cleanup (days={result['retention_days']}, dry_run={result['dry_run']}): "
        f"{result['count']} session(s) matched (cutoff={result['cutoff']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
