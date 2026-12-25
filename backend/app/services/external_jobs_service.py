"""Live job fetcher from free, public, no-key job board APIs (Arbeitnow, Remotive, Jobicy, The Muse).

Note on compliance: restricted/CAPTCHA-gated sites such as Naukri.com are NOT scraped.
Instead, we ingest real postings from open public JSON APIs and provide tailored search
deep-links for Naukri.com, LinkedIn Jobs, Internshala, and Wellfound.
"""
from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

import httpx
from sqlalchemy.orm import Session

from backend.app.db.models import JobPosting, RoleFamily
from backend.app.services.job_recommendation_service import _skill_matches


def _strip_html(raw: str, max_len: int = 360) -> str:
    if not raw:
        return ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(str(raw)))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def _infer_work_mode(location: str, is_remote: bool = False) -> str:
    loc_low = (location or "").lower()
    if is_remote or "remote" in loc_low or "anywhere" in loc_low or "worldwide" in loc_low:
        return "Remote"
    if "hybrid" in loc_low:
        return "Hybrid"
    return "Onsite"


def _infer_level(title: str, raw_level: str = "") -> str:
    blob = f"{title} {raw_level}".lower()
    if any(k in blob for k in ("intern", "trainee", "graduate", "fresher", "entry", "junior", "jr.", "jr ")):
        return "Entry / Fresher"
    if any(k in blob for k in ("senior", "sr.", "sr ", "lead", "staff", "principal", "architect")):
        return "Senior"
    return "Mid-Level"


def _fetch_arbeitnow(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    r = client.get("https://www.arbeitnow.com/api/job-board-api")
    r.raise_for_status()
    for raw in (r.json().get("data") or [])[:25]:
        url = str(raw.get("url") or "").strip()
        title = str(raw.get("title") or "").strip()
        if not url or not title:
            continue
        loc = str(raw.get("location") or "Remote").strip()
        tags = [str(t) for t in (raw.get("tags") or []) if t]
        excerpt = _strip_html(raw.get("description") or "")
        items.append({
            "source": "arbeitnow",
            "external_id": str(raw.get("slug") or url)[-120:],
            "title": title[:255],
            "company": str(raw.get("company_name") or "Unknown")[:255],
            "location": loc[:255],
            "work_mode": _infer_work_mode(loc, bool(raw.get("remote"))),
            "category": tags[0][:120] if tags else "Technology",
            "level": _infer_level(title),
            "openings_count": None,
            "salary_text": None,
            "tags": tags,
            "apply_url": url[:1024],
            "description_excerpt": excerpt,
            "published_at": str(raw.get("created_at") or ""),
        })
    return items


def _fetch_remotive(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    r = client.get("https://remotive.com/api/remote-jobs", params={"limit": 25})
    r.raise_for_status()
    for raw in (r.json().get("jobs") or [])[:25]:
        url = str(raw.get("url") or "").strip()
        title = str(raw.get("title") or "").strip()
        if not url or not title:
            continue
        loc = str(raw.get("candidate_required_location") or "Remote").strip() or "Remote"
        tags = [str(t) for t in (raw.get("tags") or []) if t]
        excerpt = _strip_html(raw.get("description") or "")
        items.append({
            "source": "remotive",
            "external_id": str(raw.get("id") or url)[-120:],
            "title": title[:255],
            "company": str(raw.get("company_name") or "Unknown")[:255],
            "location": loc[:255],
            "work_mode": "Remote",
            "category": str(raw.get("category") or "Software")[:120],
            "level": _infer_level(title, str(raw.get("job_type") or "")),
            "openings_count": None,
            "salary_text": str(raw.get("salary") or "").strip()[:120] or None,
            "tags": tags,
            "apply_url": url[:1024],
            "description_excerpt": excerpt,
            "published_at": str(raw.get("publication_date") or ""),
        })
    return items


def _fetch_jobicy(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    r = client.get("https://jobicy.com/api/v2/remote-jobs", params={"count": 20})
    r.raise_for_status()
    for raw in (r.json().get("jobs") or [])[:20]:
        url = str(raw.get("url") or "").strip()
        title = str(raw.get("jobTitle") or "").strip()
        if not url or not title:
            continue
        loc = str(raw.get("jobGeo") or "Remote").strip() or "Remote"
        industry = raw.get("jobIndustry") or []
        tags = [str(x) for x in industry] if isinstance(industry, list) else ([str(industry)] if industry else [])
        sal_min = raw.get("annualSalaryMin")
        sal_max = raw.get("annualSalaryMax")
        sal_cur = str(raw.get("salaryCurrency") or "").strip()
        sal_txt = f"{sal_cur} {sal_min}-{sal_max}".strip() if sal_min and sal_max else None
        excerpt = _strip_html(raw.get("jobExcerpt") or raw.get("jobDescription") or "")
        items.append({
            "source": "jobicy",
            "external_id": str(raw.get("id") or url)[-120:],
            "title": html.unescape(title)[:255],
            "company": html.unescape(str(raw.get("companyName") or "Unknown"))[:255],
            "location": loc[:255],
            "work_mode": "Remote",
            "category": tags[0][:120] if tags else "Technology",
            "level": _infer_level(title, str(raw.get("jobLevel") or "")),
            "openings_count": None,
            "salary_text": sal_txt[:120] if sal_txt else None,
            "tags": tags,
            "apply_url": url[:1024],
            "description_excerpt": excerpt,
            "published_at": str(raw.get("pubDate") or ""),
        })
    return items


def _fetch_themuse(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    r = client.get("https://www.themuse.com/api/public/jobs", params={"page": 1})
    r.raise_for_status()
    for raw in (r.json().get("results") or [])[:20]:
        refs = raw.get("refs") or {}
        url = str(refs.get("landing_page") or "").strip()
        title = str(raw.get("name") or "").strip()
        if not url or not title:
            continue
        locs = [str(l.get("name") or "") for l in (raw.get("locations") or []) if isinstance(l, dict)]
        loc = ", ".join(x for x in locs if x) or "Flexible"
        cats = [str(c.get("name") or "") for c in (raw.get("categories") or []) if isinstance(c, dict)]
        levels = [str(lv.get("name") or "") for lv in (raw.get("levels") or []) if isinstance(lv, dict)]
        company_obj = raw.get("company") or {}
        excerpt = _strip_html(raw.get("contents") or "")
        items.append({
            "source": "themuse",
            "external_id": str(raw.get("id") or url)[-120:],
            "title": title[:255],
            "company": str(company_obj.get("name") or "Unknown")[:255],
            "location": loc[:255],
            "work_mode": _infer_work_mode(loc),
            "category": cats[0][:120] if cats else "Technology",
            "level": _infer_level(title, " ".join(levels)),
            "openings_count": None,
            "salary_text": None,
            "tags": cats[:5],
            "apply_url": url[:1024],
            "description_excerpt": excerpt,
            "published_at": str(raw.get("publication_date") or ""),
        })
    return items


def build_platform_search_links(query: str = "", skills: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """Build legal deep-search links for major India & global job boards (no scraping)."""
    term = (query or "").strip()
    if not term and skills:
        term = " ".join(str(s) for s in skills[:3])
    if not term:
        term = "Software Developer Data Analyst"
    slug = re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-") or "software-developer"
    encoded = quote_plus(term)
    return [
        {
            "platform": "Naukri.com",
            "region": "India",
            "url": f"https://www.naukri.com/{slug}-jobs",
            "note": "Direct Naukri search (not scraped due to ToS/anti-bot)",
        },
        {
            "platform": "LinkedIn Jobs",
            "region": "Global / India",
            "url": f"https://www.linkedin.com/jobs/search/?keywords={encoded}&location=India",
            "note": "Live roles filtered for India",
        },
        {
            "platform": "Internshala",
            "region": "India (Students / Freshers)",
            "url": f"https://internshala.com/jobs/keywords-{encoded}/",
            "note": "Student & fresher openings",
        },
        {
            "platform": "Wellfound",
            "region": "Startups / Remote",
            "url": f"https://wellfound.com/jobs?query={encoded}",
            "note": "Startup engineering & data roles",
        },
    ]


def _format_salary_text(salary_min: Optional[float], salary_max: Optional[float], currency: Optional[str]) -> Optional[str]:
    cur = (currency or "INR").strip().upper()
    fmt = (lambda v: f"₹{v / 100000:.1f} LPA" if cur == "INR" and v >= 100000 else f"{'₹' if cur == 'INR' else cur + ' '}{int(round(v)):,}")
    has_min = isinstance(salary_min, (int, float)) and salary_min > 0
    has_max = isinstance(salary_max, (int, float)) and salary_max > 0
    if has_min and has_max:
        return fmt(float(salary_min)) if salary_min == salary_max else f"{fmt(float(salary_min))} – {fmt(float(salary_max))}"
    if has_min:
        return f"From {fmt(float(salary_min))}"
    if has_max:
        return f"Up to {fmt(float(salary_max))}"
    return None


def get_live_external_jobs(
    db: Session,
    *,
    query: str = "",
    source: str = "all",
    work_mode: str = "all",
    level: str = "all",
    location: str = "",
    has_salary: bool = False,
    min_salary: Optional[float] = None,
    sort: str = "default",
    limit: int = 40,
    candidate_skills: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Read the worker-maintained market catalog with filtering and sorting."""
    from backend.app.services.market_service import get_data_freshness

    freshness = get_data_freshness(db)
    q = db.query(JobPosting).filter(JobPosting.is_active.is_(True))
    if source and source.lower() != "all":
        q = q.filter(JobPosting.source == source.lower())
    if work_mode and work_mode.lower() != "all":
        q = q.filter(JobPosting.work_mode.ilike(work_mode.strip()))
    if level and level.lower() != "all":
        q = q.filter(JobPosting.level.ilike(f"%{level.strip()}%"))
    if has_salary:
        q = q.filter((JobPosting.salary_max > 0) | (JobPosting.salary_min > 0))
    if isinstance(min_salary, (int, float)) and min_salary > 0:
        q = q.filter((JobPosting.salary_max >= min_salary) | (JobPosting.salary_min >= min_salary))
    supported = {slug for slug, in db.query(RoleFamily.id).filter(
        RoleFamily.is_active.is_(True), RoleFamily.interview_supported.is_(True)
    )}
    rows = q.order_by(JobPosting.last_seen_at.desc(), JobPosting.id).limit(500).all()
    q_low = (query or "").strip().lower()
    loc_low = (location or "").strip().lower()
    cand_norm = {s.strip().lower() for s in (candidate_skills or []) if str(s).strip()}

    results: List[Dict[str, Any]] = []
    source_summary: Dict[str, int] = {}
    for row in rows:
        source_summary[row.source] = source_summary.get(row.source, 0) + 1
        skills_list = list(row.skills_json or [])
        loc_display = row.location_city or row.country or ""
        if loc_low and loc_low not in f"{loc_display} {row.country or ''}".lower():
            continue
        if q_low:
            hay = f"{row.title} {row.company} {loc_display} {row.description_excerpt or ''} {' '.join(skills_list)}".lower()
            if q_low not in hay:
                continue

        matched_skills = [s for s in skills_list if _skill_matches(cand_norm, s)] if cand_norm else []
        match_pct = (
            round(min(99.0, 20.0 + (len(matched_skills) / max(len(skills_list), 1)) * 79.0), 1)
            if (cand_norm and skills_list and matched_skills)
            else (15.0 if cand_norm else None)
        )
        sal_min = float(row.salary_min) if row.salary_min is not None else None
        sal_max = float(row.salary_max) if row.salary_max is not None else None
        results.append({
            "id": row.id,
            "source": row.source,
            "title": row.title,
            "company": row.company,
            "location": loc_display,
            "work_mode": row.work_mode,
            "category": row.role_family_id,
            "level": row.level,
            "openings_count": row.vacancies_stated,
            "openings_label": f"{row.vacancies_stated} vacancies stated" if row.vacancies_stated else "Vacancies not disclosed",
            "salary_min": sal_min,
            "salary_max": sal_max,
            "salary_currency": row.salary_currency,
            "salary_text": _format_salary_text(sal_min, sal_max, row.salary_currency),
            "skills": skills_list,
            "matched_skills": matched_skills,
            "match_score": match_pct,
            "apply_url": row.apply_url,
            "description_excerpt": row.description_excerpt,
            "interview_job_id": row.role_family_id if row.role_family_id in supported else None,
            "published_at": row.posted_at.isoformat() if row.posted_at else None,
            "fetched_at": row.last_seen_at.isoformat(),
        })

    sort_key = (sort or "default").strip().lower()
    if sort_key == "salary_desc":
        results.sort(key=lambda x: (x["salary_max"] is None and x["salary_min"] is None, -(x["salary_max"] or x["salary_min"] or 0.0)))
    elif sort_key == "salary_asc":
        results.sort(key=lambda x: (x["salary_min"] is None and x["salary_max"] is None, (x["salary_min"] or x["salary_max"] or 0.0)))
    elif sort_key == "newest":
        results.sort(key=lambda x: (x["published_at"] or x["fetched_at"] or ""), reverse=True)
    elif sort_key == "company":
        results.sort(key=lambda x: (x["company"] or "").lower())
    elif sort_key == "title":
        results.sort(key=lambda x: (x["title"] or "").lower())
    elif sort_key == "match" or (sort_key == "default" and cand_norm):
        results.sort(key=lambda x: -(x["match_score"] or 0.0))

    return {
        "jobs": results[:limit],
        "total_matched": len(results),
        "total_cached": len(rows),
        "sources": source_summary,
        "last_refreshed_at": freshness["data_as_of"],
        "is_stale": freshness["is_stale"],
        "external_search_links": build_platform_search_links(query, candidate_skills),
        "compliance_note": "Listings come from stored provider feeds. Naukri/LinkedIn/Internshala open directly via search links to respect anti-bot terms.",
    }
