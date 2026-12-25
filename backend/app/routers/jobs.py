"""API endpoints for job listings and Trie-based search."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.app.algorithms.trie import Trie
from backend.app.db.database import get_db
from backend.app.db.models import User
from backend.app.services.authorization import ADMIN_ROLES, get_current_user, get_user_when_auth_enabled, require_roles
from backend.app.services.external_jobs_service import get_live_external_jobs
from backend.app.services.job_recommendation_service import compute_recommendations_for_user

router = APIRouter(prefix="/api/jobs", tags=["Jobs"])

@router.get("", response_model=List[Dict[str, Any]])
@router.get("/", response_model=List[Dict[str, Any]])
def list_jobs(db: Session = Depends(get_db)):
    """Retrieve selectable real role families (legacy fictional jobs excluded)."""
    from backend.app.db.models import RoleFamily, RoleMarketStats

    families = db.query(RoleFamily).filter(RoleFamily.is_active == True).order_by(RoleFamily.display_name.asc()).all()  # noqa: E712
    if families:
        stats_rows = db.query(RoleMarketStats).filter(RoleMarketStats.city.is_(None)).all()
        stats_map = {s.role_family_id: s for s in stats_rows}
        out = []
        for fam in families:
            st = stats_map.get(fam.id)
            out.append({
                "id": fam.id,
                "title": fam.display_name,
                "company": "India / Global Market",
                "company_id": None,
                "description": fam.description,
                "aliases": fam.aliases_json or [],
                "required_skills": fam.skills_required_json or [],
                "preferred_skills": fam.skills_preferred_json or [],
                "min_experience_years": 0,
                "education_levels": [],
                "question_domains": fam.question_domains_json or [],
                "pass_threshold": 0.65,
                "coverage_questions": fam.coverage_questions,
                "interview_supported": fam.interview_supported,
                "open_postings": st.open_postings if st else 0,
                "new_last_7d": st.new_last_7d if st else 0,
                "is_role_family": True,
            })
        out.sort(key=lambda r: (-r["open_postings"], not r["interview_supported"], r["title"]))
        return out

    return []


@router.get("/search", response_model=List[Dict[str, Any]])
def search_jobs(q: str = Query("", min_length=1), db: Session = Depends(get_db)):
    """Build a small prefix index over the current selectable catalog."""
    roles = list_jobs(db)
    prefix = q.strip().lower()
    trie = Trie()
    by_term: Dict[str, set[str]] = {}
    for role in roles:
        for label in [role["title"], *role["aliases"], *role["required_skills"], *role["preferred_skills"]]:
            for term in [label.lower(), *label.lower().split()]:
                trie.insert(term)
                by_term.setdefault(term, set()).add(role["id"])
    matched = {slug for term in trie.autocomplete(prefix) for slug in by_term[term]}
    return [r for r in roles if r["id"] in matched or prefix in r["title"].lower()]


@router.get("/recommendations", response_model=Dict[str, Any])
def get_job_recommendations(
    limit: int = Query(default=12, ge=1, le=30),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return personalized job & role-template recommendations without requiring prior interviews."""
    return compute_recommendations_for_user(db, current_user, limit=limit)


@router.get("/live", response_model=Dict[str, Any])
def list_live_external_jobs(
    q: str = Query(default=""),
    source: str = Query(default="all"),
    work_mode: str = Query(default="all"),
    level: str = Query(default="all"),
    location: str = Query(default=""),
    has_salary: bool = Query(default=False),
    min_salary: Optional[float] = Query(default=None, ge=0),
    sort: str = Query(default="default"),
    limit: int = Query(default=40, ge=1, le=100),
    current_user: Optional[User] = Depends(get_user_when_auth_enabled),
    db: Session = Depends(get_db),
):
    """Return stored worker results with filters, sorting, and platform search links."""
    cand_skills: List[str] = []
    if current_user is not None:
        from backend.app.db.models import CandidateProfile
        prof = db.query(CandidateProfile).filter(CandidateProfile.user_id == current_user.id).first()
        if prof and prof.technical_skills_json:
            cand_skills = list(prof.technical_skills_json)
    return get_live_external_jobs(
        db,
        query=q,
        source=source,
        work_mode=work_mode,
        level=level,
        location=location,
        has_salary=has_salary,
        min_salary=min_salary,
        sort=sort,
        limit=limit,
        candidate_skills=cand_skills,
    )


@router.post("/live/refresh", response_model=Dict[str, Any])
def refresh_live_external_jobs(
    admin_user: User = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
):
    """Keep the old admin URL as an alias for the same rate-limited queue."""
    from backend.app.routers.market import trigger_market_refresh
    return trigger_market_refresh(admin=admin_user, db=db)


@router.get("/{job_id}", response_model=Dict[str, Any])
def get_job(job_id: str, db: Session = Depends(get_db)):
    """Retrieve details of a specific job profile."""
    for role in list_jobs(db):
        if role["id"] == job_id:
            return role
    raise HTTPException(status_code=404, detail="Role family not found.")
