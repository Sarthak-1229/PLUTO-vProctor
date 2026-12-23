"""Real job-market API router (P6): DB-only reads + admin-queued ingestion refresh."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.app.db.database import get_db
from backend.app.db.models import User
from backend.app.services.authorization import ADMIN_ROLES, require_roles
from backend.app.services.durable_job_queue import enqueue_market_ingest_job
from backend.app.services.market_service import (
    get_market_role_detail,
    get_market_role_postings,
    get_market_roles,
    get_market_status,
    get_trending_skills,
)
from backend.app.services.security_service import enforce_rate_limit

router = APIRouter(tags=["Market"])


@router.get("/api/market/roles")
def list_market_roles(
    city: Optional[str] = Query(None),
    level: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """List real role families with DB-backed open postings counts (never calls external APIs)."""
    return get_market_roles(db, city=city, level=level, q=q)


@router.get("/api/market/roles/{family}")
def get_role_detail(
    family: str,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Detailed market demand stats, top skills, companies, and city/source breakdown for a role family."""
    data = get_market_role_detail(db, family)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Role family '{family}' not found.")
    return data


@router.get("/api/market/roles/{family}/postings")
def list_role_postings(
    family: str,
    city: Optional[str] = Query(None),
    work_mode: Optional[str] = Query(None),
    level: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Paginated active job postings mapped to the given role family."""
    return get_market_role_postings(
        db,
        family,
        city=city,
        work_mode=work_mode,
        level=level,
        page=page,
        page_size=page_size,
    )


@router.get("/api/market/skills/trending")
def trending_skills(
    limit: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Most requested skills across active postings over the last 30 days."""
    return get_trending_skills(db, limit=limit)


@router.get("/api/market/status")
def market_status(
    _admin: User = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Admin diagnostic view of last ingestion run per source, mapping coverage, and unmet demand."""
    return get_market_status(db)


@router.post("/api/admin/market/refresh")
def trigger_market_refresh(
    admin: User = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Admin-only: enqueue a durable MARKET_INGEST job for the worker (never runs inline)."""
    enforce_rate_limit(f"market_refresh:{admin.id}", limit=3, window_seconds=300)
    job = enqueue_market_ingest_job(db, payload={"requested_by": admin.id})
    return {
        "status": "queued",
        "job_id": job.id,
        "kind": job.kind,
        "message": "Market ingestion job queued for the background worker.",
    }
