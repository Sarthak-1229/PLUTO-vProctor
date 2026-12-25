"""Real job-market API router (P6): DB-only reads + admin-queued ingestion refresh."""
from __future__ import annotations

import asyncio
from weakref import WeakKeyDictionary
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response

from backend.app.db.database import SessionLocal, get_db
from backend.app.db.models import User
from backend.app.services.authorization import ADMIN_ROLES, require_roles
from backend.app.services.durable_job_queue import enqueue_market_ingest_job
from backend.app.services.market_service import (
    cache_market_response,
    get_cached_market_entry,
    get_market_role_detail,
    get_market_role_postings,
    get_market_roles,
    get_market_status,
    get_trending_skills,
)
from backend.app.services.security_service import enforce_rate_limit

router = APIRouter(tags=["Market"])

# Keep locks bounded and local to the serving event loop.
_READ_LOCKS = WeakKeyDictionary()


async def market_sessions() -> Callable:
    """Cache hits need neither a database session nor a worker thread."""
    return SessionLocal


def _load_public_data(sessions: Callable, read: Callable, args, kwargs):
    # Return the connection on the DB thread before scheduling response handling.
    with sessions() as db:
        return read(db, *args, **kwargs)


_MARKET_CACHE_CONTROL = "public, max-age=60, stale-while-revalidate=240"


def _build_cached_response(body: bytes, etag: str, request: Optional[Request]) -> Response:
    headers = {
        "ETag": etag,
        "Cache-Control": _MARKET_CACHE_CONTROL,
    }
    inm = request.headers.get("if-none-match") if request is not None else None
    if inm and inm.strip() == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


async def _public_read(request: Optional[Request], sessions: Callable, read: Callable, *args, **kwargs) -> Response:
    key = (sessions, read, args, tuple(kwargs.items()))
    # Lock-free fast path on cache hits so 100 concurrent readers never contend on asyncio.Lock
    cached = get_cached_market_entry(key)
    if cached is not None:
        return _build_cached_response(cached[0], cached[1], request)

    locks = _READ_LOCKS.setdefault(asyncio.get_running_loop(), {})
    lock = locks.setdefault(hash(key) % 64, asyncio.Lock())
    async with lock:
        cached = get_cached_market_entry(key)
        if cached is not None:
            return _build_cached_response(cached[0], cached[1], request)
        data = await run_in_threadpool(_load_public_data, sessions, read, args, kwargs)
        if data is None:
            raise HTTPException(status_code=404, detail="Role family not found.")
        body = JSONResponse(data).body
        # Unsupported detail reads must still record each view as unmet demand.
        if data.get("interview_supported") is not False:
            etag = cache_market_response(key, body)
        else:
            import hashlib
            etag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
    return _build_cached_response(body, etag, request)


@router.get("/api/market/roles")
async def list_market_roles(
    request: Request,
    city: Optional[str] = Query(None),
    level: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    sessions: Callable = Depends(market_sessions),
) -> Response:
    """List real role families with DB-backed open postings counts (never calls external APIs)."""
    return await _public_read(request, sessions, get_market_roles, city=city, level=level, q=q)


@router.get("/api/market/roles/{family}")
async def get_role_detail(
    request: Request,
    family: str,
    sessions: Callable = Depends(market_sessions),
) -> Response:
    """Detailed market demand stats, top skills, companies, and city/source breakdown for a role family."""
    return await _public_read(request, sessions, get_market_role_detail, family)


@router.get("/api/market/roles/{family}/postings")
async def list_role_postings(
    request: Request,
    family: str,
    city: Optional[str] = Query(None),
    work_mode: Optional[str] = Query(None),
    level: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    has_salary: bool = Query(False),
    min_salary: Optional[float] = Query(None, ge=0),
    sort: str = Query("newest"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    sessions: Callable = Depends(market_sessions),
) -> Response:
    """Paginated active job postings mapped to the given role family with full filters and sorting."""
    return await _public_read(
        request,
        sessions, get_market_role_postings,
        family,
        city=city,
        work_mode=work_mode,
        level=level,
        source=source,
        query=q,
        has_salary=has_salary,
        min_salary=min_salary,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/api/market/skills/trending")
async def trending_skills(
    request: Request,
    limit: int = Query(25, ge=1, le=100),
    sessions: Callable = Depends(market_sessions),
) -> Response:
    """Most requested skills across active postings over the last 30 days."""
    return await _public_read(request, sessions, get_trending_skills, limit=limit)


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
