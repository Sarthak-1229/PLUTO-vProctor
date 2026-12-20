"""Live job fetcher from free, public, no-key job board APIs (Arbeitnow, Remotive, Jobicy, The Muse).

Note on compliance: restricted/CAPTCHA-gated sites such as Naukri.com are NOT scraped.
Instead, we ingest real postings from open public JSON APIs and provide tailored search
deep-links for Naukri.com, LinkedIn Jobs, Internshala, and Wellfound.
"""
from __future__ import annotations

import datetime
import html
import logging
import re
from typing import Any, Dict, List, Optional, Set
from urllib.parse import quote_plus

import httpx
from sqlalchemy.orm import Session

from backend.app.db.models import ExternalJobPosting, Job
from backend.app.services.job_recommendation_service import _skill_matches
from backend.app.services.resume_service import resume_service

logger = logging.getLogger("pluto.external_jobs")

CACHE_TTL_HOURS = 6
REQUEST_TIMEOUT_SEC = 8.0


def _utcnow_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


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


def _extract_job_skills(title: str, tags: List[str], excerpt: str) -> List[str]:
    blob = f"{title} {' '.join(tags)} {excerpt}"
    detected = resume_service._extract_exact_skills(blob)
    for t in tags:
        clean = str(t).strip()
        if 2 <= len(clean) <= 32 and clean.lower() not in {d.lower() for d in detected}:
            detected.append(clean)
    return detected[:12]


def _map_to_local_job_id(title: str, skills: List[str], local_jobs: List[Job]) -> Optional[str]:
    """Map an external job posting to the closest local mock-interview job role."""
    if not local_jobs:
        return None
    title_low = title.lower()
    skill_set = {s.lower() for s in skills}
    best_id = None
    best_score = -1.0

    for j in local_jobs:
        score = 0.0
        j_title_low = (j.title or "").lower()
        for word in re.findall(r"[a-z0-9]+", j_title_low):
            if len(word) >= 4 and word in title_low:
                score += 2.0
        for req in (j.required_skills or []):
            if _skill_matches(skill_set, req):
                score += 3.0
        for pref in (j.preferred_skills or []):
            if _skill_matches(skill_set, pref):
                score += 1.0
        if "data" in title_low and "data" in j_title_low:
            score += 4.0
        if "frontend" in title_low and "frontend" in j_title_low:
            score += 4.0
        if "backend" in title_low and "backend" in j_title_low:
            score += 4.0
        if "security" in title_low and "security" in j_title_low:
            score += 4.0
        if ("cloud" in title_low or "devops" in title_low or "sre" in title_low) and ("cloud" in j_title_low or "devops" in j_title_low):
            score += 4.0
        if ("ml" in title_low or "machine learning" in title_low or "ai " in title_low) and "machine learning" in j_title_low:
            score += 4.0
        if score > best_score:
            best_score = score
            best_id = j.id

    return best_id or local_jobs[0].id


def _fetch_arbeitnow(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    try:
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
    except Exception as exc:
        logger.warning("Arbeitnow fetch skipped: %s", exc)
    return items


def _fetch_remotive(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    try:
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
    except Exception as exc:
        logger.warning("Remotive fetch skipped: %s", exc)
    return items


def _fetch_jobicy(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    try:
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
    except Exception as exc:
        logger.warning("Jobicy fetch skipped: %s", exc)
    return items


def _fetch_themuse(client: httpx.Client) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    try:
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
    except Exception as exc:
        logger.warning("The Muse fetch skipped: %s", exc)
    return items


def refresh_external_jobs(db: Session) -> Dict[str, Any]:
    """Fetch fresh postings from free public job APIs and persist them in SQLite/PostgreSQL."""
    local_jobs = db.query(Job).all()
    raw_items: List[Dict[str, Any]] = []
    source_counts: Dict[str, int] = {}

    headers = {"User-Agent": "PLUTO-vProctor/1.0 (+https://plutovproctor.development.catalystappsail.in)"}
    with httpx.Client(timeout=REQUEST_TIMEOUT_SEC, headers=headers, follow_redirects=True) as client:
        for fn, name in (
            (_fetch_arbeitnow, "arbeitnow"),
            (_fetch_remotive, "remotive"),
            (_fetch_jobicy, "jobicy"),
            (_fetch_themuse, "themuse"),
        ):
            fetched = fn(client)
            source_counts[name] = len(fetched)
            raw_items.extend(fetched)

    now = _utcnow_naive()
    saved = 0
    seen_ids: Set[str] = set()

    for it in raw_items:
        rec_id = f"{it['source']}_{re.sub(r'[^a-zA-Z0-9_-]', '_', it['external_id'])}"[:96]
        if rec_id in seen_ids:
            continue
        seen_ids.add(rec_id)

        skills = _extract_job_skills(it["title"], it.get("tags") or [], it.get("description_excerpt") or "")
        mapped_id = _map_to_local_job_id(it["title"], skills, local_jobs)

        existing = db.query(ExternalJobPosting).filter(ExternalJobPosting.id == rec_id).first()
        if existing:
            existing.title = it["title"]
            existing.company = it["company"]
            existing.location = it["location"]
            existing.work_mode = it["work_mode"]
            existing.category = it.get("category")
            existing.level = it.get("level")
            existing.openings_count = it.get("openings_count")
            existing.salary_text = it.get("salary_text")
            existing.skills_json = skills
            existing.apply_url = it["apply_url"]
            existing.description_excerpt = it.get("description_excerpt")
            existing.mapped_job_id = mapped_id
            existing.published_at = it.get("published_at")
            existing.fetched_at = now
            existing.is_active = True
        else:
            db.add(
                ExternalJobPosting(
                    id=rec_id,
                    source=it["source"],
                    external_id=it["external_id"],
                    title=it["title"],
                    company=it["company"],
                    location=it["location"],
                    work_mode=it["work_mode"],
                    category=it.get("category"),
                    level=it.get("level"),
                    openings_count=it.get("openings_count"),
                    salary_text=it.get("salary_text"),
                    skills_json=skills,
                    apply_url=it["apply_url"],
                    description_excerpt=it.get("description_excerpt"),
                    mapped_job_id=mapped_id,
                    published_at=it.get("published_at"),
                    fetched_at=now,
                    is_active=True,
                )
            )
        saved += 1

    if saved > 0:
        db.commit()

    return {
        "refreshed_at": now.isoformat(),
        "saved_count": saved,
        "source_counts": source_counts,
    }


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


def get_live_external_jobs(
    db: Session,
    *,
    query: str = "",
    source: str = "all",
    work_mode: str = "all",
    limit: int = 40,
    force_refresh: bool = False,
    candidate_skills: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Return cached live job postings (auto-refreshing if empty or older than TTL)."""
    now = _utcnow_naive()
    latest_row = (
        db.query(ExternalJobPosting)
        .filter(ExternalJobPosting.is_active.is_(True))
        .order_by(ExternalJobPosting.fetched_at.desc())
        .first()
    )
    is_stale = latest_row is None or (now - latest_row.fetched_at) > datetime.timedelta(hours=CACHE_TTL_HOURS)
    refresh_meta = None
    if force_refresh or is_stale:
        refresh_meta = refresh_external_jobs(db)

    q = db.query(ExternalJobPosting).filter(ExternalJobPosting.is_active.is_(True))
    if source and source.lower() != "all":
        q = q.filter(ExternalJobPosting.source == source.lower())
    if work_mode and work_mode.lower() != "all":
        q = q.filter(ExternalJobPosting.work_mode.ilike(work_mode.strip()))

    rows = q.order_by(ExternalJobPosting.fetched_at.desc()).limit(200).all()
    q_low = (query or "").strip().lower()
    cand_norm = {s.strip().lower() for s in (candidate_skills or []) if str(s).strip()}

    results: List[Dict[str, Any]] = []
    source_summary: Dict[str, int] = {}
    for row in rows:
        source_summary[row.source] = source_summary.get(row.source, 0) + 1
        skills_list = list(row.skills_json or [])
        if q_low:
            hay = f"{row.title} {row.company} {row.location} {row.category or ''} {' '.join(skills_list)}".lower()
            if q_low not in hay:
                continue

        matched_skills = [s for s in skills_list if _skill_matches(cand_norm, s)] if cand_norm else []
        match_pct = (
            round(min(99.0, 20.0 + (len(matched_skills) / max(len(skills_list), 1)) * 79.0), 1)
            if (cand_norm and skills_list and matched_skills)
            else (15.0 if cand_norm else None)
        )
        results.append({
            "id": row.id,
            "source": row.source,
            "title": row.title,
            "company": row.company,
            "location": row.location,
            "work_mode": row.work_mode,
            "category": row.category,
            "level": row.level,
            "openings_count": row.openings_count,
            "openings_label": f"{row.openings_count} seats" if row.openings_count else "Open (seats not disclosed)",
            "salary_text": row.salary_text,
            "skills": skills_list,
            "matched_skills": matched_skills,
            "match_score": match_pct,
            "apply_url": row.apply_url,
            "description_excerpt": row.description_excerpt,
            "interview_job_id": row.mapped_job_id,
            "published_at": row.published_at,
            "fetched_at": row.fetched_at.isoformat() if row.fetched_at else None,
        })

    if cand_norm:
        results.sort(key=lambda x: -(x["match_score"] or 0.0))

    return {
        "jobs": results[:limit],
        "total_cached": len(rows),
        "sources": source_summary,
        "last_refreshed_at": latest_row.fetched_at.isoformat() if (latest_row and not refresh_meta) else (refresh_meta or {}).get("refreshed_at"),
        "refresh_meta": refresh_meta,
        "external_search_links": build_platform_search_links(query, candidate_skills),
        "compliance_note": "Live jobs are fetched from free public APIs (Arbeitnow, Remotive, Jobicy, The Muse). Naukri/LinkedIn/Internshala open directly via search links to respect anti-bot terms.",
    }
