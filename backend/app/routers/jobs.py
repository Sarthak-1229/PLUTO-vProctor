"""API endpoints for job listings and Trie-based search."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.app.algorithms.trie import Trie
from backend.app.db.database import get_db
from backend.app.db.models import Company, Job, User
from backend.app.services.authorization import ADMIN_ROLES, get_current_user, get_user_when_auth_enabled, require_roles
from backend.app.services.external_jobs_service import get_live_external_jobs, refresh_external_jobs
from backend.app.services.job_recommendation_service import compute_recommendations_for_user
from backend.app.services.security_service import enforce_rate_limit

router = APIRouter(prefix="/api/jobs", tags=["Jobs"])

# In-memory Trie index for fast prefix autocomplete
job_trie = Trie()
_job_index: Dict[str, List[Dict[str, Any]]] = {}  # prefix -> jobs list


def _build_trie_index(db: Session):
    global job_trie, _job_index
    if _job_index:
        return
    jobs = db.query(Job).all()
    for j in jobs:
        j_dict = {
            "id": j.id,
            "title": j.title,
            "company": j.company,
            "company_id": j.company_id,
            "required_skills": j.required_skills or [],
            "preferred_skills": j.preferred_skills or [],
            "min_experience_years": j.min_experience_years,
            "education_levels": j.education_levels or [],
            "question_domains": j.question_domains or [],
            "pass_threshold": j.pass_threshold,
        }
        # Index title tokens
        for token in j.title.lower().split():
            clean = "".join(c for c in token if c.isalnum())
            if len(clean) >= 2:
                job_trie.insert(clean)
                _job_index.setdefault(clean, []).append(j_dict)
        # Index company tokens
        for token in (j.company or "").lower().split():
            clean = "".join(c for c in token if c.isalnum())
            if len(clean) >= 2:
                job_trie.insert(clean)
                _job_index.setdefault(clean, []).append(j_dict)
        # Index skills
        for skill in (j.required_skills or []):
            for token in skill.lower().split():
                clean = "".join(c for c in token if c.isalnum())
                if len(clean) >= 2:
                    job_trie.insert(clean)
                    _job_index.setdefault(clean, []).append(j_dict)


@router.get("", response_model=List[Dict[str, Any]])
@router.get("/", response_model=List[Dict[str, Any]])
def list_jobs(db: Session = Depends(get_db)):
    """Retrieve all available job profiles."""
    jobs = db.query(Job).all()
    if not jobs:
        import json
        from backend.app.config import settings
        jobs_file = settings.APP_DIR / "data" / "jobs.json"
        if jobs_file.exists():
            with open(jobs_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("jobs", [])
    return [
        {
            "id": j.id,
            "title": j.title,
            "company": j.company,
            "company_id": j.company_id,
            "required_skills": j.required_skills or [],
            "preferred_skills": j.preferred_skills or [],
            "min_experience_years": j.min_experience_years,
            "education_levels": j.education_levels or [],
            "question_domains": j.question_domains or [],
            "pass_threshold": j.pass_threshold,
        }
        for j in jobs
    ]


@router.get("/search", response_model=List[Dict[str, Any]])
def search_jobs(q: str = Query("", min_length=1), db: Session = Depends(get_db)):
    """Search job listings using the hand-implemented Trie index."""
    _build_trie_index(db)
    query_clean = "".join(c for c in q.lower().strip() if c.isalnum())
    if not query_clean:
        return list_jobs(db)

    # Use Trie autocomplete to find matching keywords
    matching_words = job_trie.autocomplete(query_clean)[:10]
    seen_job_ids = set()
    results = []

    for word in matching_words:
        for job in _job_index.get(word, []):
            if job["id"] not in seen_job_ids:
                seen_job_ids.add(job["id"])
                results.append(job)

    # Fallback substring search if Trie had no matches
    if not results:
        all_jobs = db.query(Job).all()
        q_low = q.lower()
        for j in all_jobs:
            if (
                q_low in j.title.lower()
                or q_low in j.company.lower()
                or any(q_low in s.lower() for s in (j.required_skills or []))
                or any(q_low in d.lower() for d in (j.question_domains or []))
            ):
                if j.id not in seen_job_ids:
                    seen_job_ids.add(j.id)
                    results.append({
                        "id": j.id,
                        "title": j.title,
                        "company": j.company,
                        "company_id": j.company_id,
                        "required_skills": j.required_skills or [],
                        "preferred_skills": j.preferred_skills or [],
                        "min_experience_years": j.min_experience_years,
                        "education_levels": j.education_levels or [],
                        "question_domains": j.question_domains or [],
                        "pass_threshold": j.pass_threshold,
                    })

    return results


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
    limit: int = Query(default=40, ge=1, le=100),
    refresh: bool = Query(default=False),
    current_user: Optional[User] = Depends(get_user_when_auth_enabled),
    db: Session = Depends(get_db),
):
    """Return live jobs fetched from open/public APIs (Arbeitnow, Remotive, Jobicy, The Muse) + platform search links."""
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
        limit=limit,
        force_refresh=refresh,
        candidate_skills=cand_skills,
    )


@router.post("/live/refresh", response_model=Dict[str, Any])
def refresh_live_external_jobs(
    admin_user: User = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
):
    """Force-refresh cached live postings from free public job board APIs (admin + rate-limited)."""
    enforce_rate_limit(f"jobs_live_refresh:{admin_user.id}", limit=3, window_seconds=300)
    return refresh_external_jobs(db)


@router.get("/{job_id}", response_model=Dict[str, Any])
def get_job(job_id: str, db: Session = Depends(get_db)):
    """Retrieve details of a specific job profile."""
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "company_id": job.company_id,
        "required_skills": job.required_skills or [],
        "preferred_skills": job.preferred_skills or [],
        "min_experience_years": job.min_experience_years,
        "education_levels": job.education_levels or [],
        "question_domains": job.question_domains or [],
        "pass_threshold": job.pass_threshold,
    }
