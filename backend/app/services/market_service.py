"""Real job-market service: role taxonomy sync, ingestion, stats rebuild, and DB-only cached reads (P6).

Guarantees:
- User requests NEVER call outbound job APIs; all `get_market_*` helpers read DB only.
- Every `open_postings` count traces directly to active `job_postings` rows in the DB
  (`count_basis = "db_active_postings"`); API-reported totals are stored separately
  in `api_reported_total` for transparency.
- Fictional legacy `Job` rows are marked `is_legacy=True`, never deleted, so old
  sessions and reports remain intact.
"""
from __future__ import annotations

import collections
import datetime
import hashlib
import json
import logging
import statistics
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.models import (
    IngestionRun,
    Job,
    JobPosting,
    RoleFamily,
    RoleMarketStats,
    UnmetRoleDemand,
)
from backend.app.services.job_sources import (
    INDIA_TOP_CITIES,
    JobSource,
    RawJob,
    get_default_job_sources,
)
from backend.app.services.resume_service import resume_service
from backend.app.services.role_mapper import map_role_family
from backend.app.services.provider_diagnostics import provider_error

logger = logging.getLogger("pluto.market_service")

_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SEC = 300.0  # 5 minutes
_RESPONSE_CACHE: Dict[tuple, Tuple[float, bytes, str]] = {}


def _utcnow_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def clear_market_cache() -> None:
    with _CACHE_LOCK:
        _RESPONSE_CACHE.clear()


def get_cached_market_entry(key: tuple) -> Optional[Tuple[bytes, str]]:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _RESPONSE_CACHE.get(key)
        if entry and entry[0] > now:
            return entry[1], entry[2]
    return None


def get_cached_market_response(key: tuple) -> Optional[bytes]:
    entry = get_cached_market_entry(key)
    return entry[0] if entry is not None else None


def cache_market_response(key: tuple, val: bytes, etag: Optional[str] = None) -> str:
    tag = etag or f'"{hashlib.sha256(val).hexdigest()[:16]}"'
    with _CACHE_LOCK:
        if len(_RESPONSE_CACHE) > 256:
            _RESPONSE_CACHE.clear()
        _RESPONSE_CACHE[key] = (time.monotonic() + _CACHE_TTL_SEC, val, tag)
    return tag


def _load_domain_question_counts() -> Dict[str, int]:
    """Count real questions per domain from processed/questions.json."""
    q_path = settings.PROCESSED_DATA_DIR / "questions.json"
    if not q_path.exists():
        return {}
    try:
        with open(q_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        counts = collections.Counter(
            str(q.get("domain") or "General") for q in data
            if q.get("split") in {"train", "val"} and q.get("spoken_ok", True)
        )
        return dict(counts)
    except Exception as exc:
        logger.warning("Failed to read domain question counts from %s: %s", q_path, exc)
        return {}


def sync_role_families_from_disk(db: Session, *, mark_legacy_jobs: bool = True) -> int:
    """Seed/refresh role_families from role_families.json with real dataset coverage counts."""
    rf_path = settings.APP_DIR / "data" / "role_families.json"
    if not rf_path.exists():
        logger.warning("role_families.json not found at %s", rf_path)
        return 0

    with open(rf_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    items = payload.get("role_families") or []

    domain_counts = _load_domain_question_counts()
    min_q = int(getattr(settings, "ROLE_COVERAGE_MIN_QUESTIONS", 40))
    min_dom = int(getattr(settings, "ROLE_COVERAGE_MIN_DOMAINS", 2))

    count = 0
    for item in items:
        fid = str(item.get("id") or "").strip()
        if not fid:
            continue
        q_domains = list(dict.fromkeys(str(d) for d in (item.get("question_domains") or []) if d))
        coverage = sum(domain_counts.get(d, 0) for d in q_domains)
        supported = coverage >= min_q and sum(domain_counts.get(d, 0) > 0 for d in q_domains) >= min_dom

        existing = db.query(RoleFamily).filter(RoleFamily.id == fid).first()
        if existing is None:
            existing = RoleFamily(id=fid, display_name=str(item.get("display_name") or fid))
            db.add(existing)

        existing.display_name = str(item.get("display_name") or fid)
        existing.description = str(item.get("description") or "")
        existing.aliases_json = [str(a) for a in (item.get("aliases") or []) if a]
        existing.skills_required_json = [str(s) for s in (item.get("skills_required") or []) if s]
        existing.skills_preferred_json = [str(s) for s in (item.get("skills_preferred") or []) if s]
        existing.question_domains_json = q_domains
        existing.seniority_levels_json = [str(l) for l in (item.get("seniority_levels") or ["fresher", "mid", "senior"])]
        existing.coverage_questions = int(coverage)
        existing.interview_supported = bool(supported)
        existing.is_active = bool(item.get("is_active", True))
        count += 1

    if mark_legacy_jobs:
        # Mark the 18 fictional catalog jobs as legacy without deleting historical references
        catalog_path = settings.APP_DIR / "data" / "jobs.json"
        legacy = json.loads(catalog_path.read_text(encoding="utf-8"))["jobs"]
        ids = [row["id"] for row in legacy]
        db.query(Job).filter(Job.id.in_(ids), Job.is_legacy.is_(False)).update(
            {"is_legacy": True}, synchronize_session="fetch"
        )

    db.commit()
    clear_market_cache()
    return count


def get_role_families_as_dicts(db: Session) -> List[Dict[str, Any]]:
    rows = db.query(RoleFamily).filter(RoleFamily.is_active == True).order_by(RoleFamily.display_name.asc()).all()  # noqa: E712
    return [
        {
            "id": r.id,
            "display_name": r.display_name,
            "description": r.description,
            "aliases": r.aliases_json or [],
            "skills_required": r.skills_required_json or [],
            "skills_preferred": r.skills_preferred_json or [],
            "question_domains": r.question_domains_json or [],
            "seniority_levels": r.seniority_levels_json or [],
            "coverage_questions": r.coverage_questions,
            "interview_supported": r.interview_supported,
        }
        for r in rows
    ]


def build_query_plan(families: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Build India-focused query plan using role family display names + top cities."""
    plan: List[Dict[str, str]] = []
    # Core high-demand aliases across India first
    for fam in families[:12]:
        plan.append({"what": fam["display_name"], "where": "India"})
    # Top India tech hub queries
    for city in INDIA_TOP_CITIES[:6]:
        plan.append({"what": "software engineer", "where": city})
    return plan


def _extract_skills_from_raw(raw: RawJob) -> List[str]:
    blob = f"{raw.title} {' '.join(raw.tags)} {raw.description_excerpt}"
    detected = resume_service._extract_exact_skills(blob)
    seen = {d.lower() for d in detected}
    for t in raw.tags:
        clean = str(t).strip()
        if 2 <= len(clean) <= 32 and clean.lower() not in seen:
            detected.append(clean)
            seen.add(clean.lower())
    return detected[:15]


def _richness_score(raw: RawJob) -> int:
    score = 0
    if raw.salary_min or raw.salary_max:
        score += 3
    if raw.vacancies_stated is not None:
        score += 2
    if raw.posted_at is not None:
        score += 1
    if len(raw.description_excerpt or "") >= 120:
        score += 2
    if raw.company and raw.company.lower() != "unknown":
        score += 1
    return score


def _existing_richness(row: JobPosting) -> int:
    score = 0
    if row.salary_min or row.salary_max:
        score += 3
    if row.vacancies_stated is not None:
        score += 2
    if row.posted_at is not None:
        score += 1
    if len(row.description_excerpt or "") >= 120:
        score += 2
    if row.company and row.company.lower() != "unknown":
        score += 1
    return score


def ingest_market_jobs(
    db: Session,
    *,
    sources: Optional[Sequence[JobSource]] = None,
    queries: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Run ingestion across all enabled JobSources independently and rebuild role_market_stats."""
    if db.query(RoleFamily).count() == 0:
        sync_role_families_from_disk(db)

    families = get_role_families_as_dicts(db)
    query_plan = queries if queries is not None else build_query_plan(families)
    active_sources = list(sources) if sources is not None else get_default_job_sources()
    expiry_days = int(getattr(settings, "MARKET_POSTING_EXPIRY_DAYS", 30))
    missed_limit = int(getattr(settings, "MARKET_MISSED_RUNS_LIMIT", 2))
    now = _utcnow_naive()
    expiry_cutoff = now - datetime.timedelta(days=expiry_days)

    summary: Dict[str, Any] = {
        "started_at": now.isoformat(),
        "sources": [],
        "total_fetched": 0,
        "total_inserted": 0,
        "total_updated": 0,
        "total_deactivated": 0,
    }

    for src in active_sources:
        if not src.is_enabled():
            summary["sources"].append({"source": src.name, "status": "skipped_disabled"})
            continue

        if src.name == "adzuna":
            from backend.app.services.interview_cap import get_ist_date_str
            today_ist_start = datetime.datetime.strptime(get_ist_date_str(now), "%Y-%m-%d") - datetime.timedelta(hours=5, minutes=30)
            today_runs = (
                db.query(IngestionRun)
                .filter(
                    IngestionRun.source == "adzuna",
                    IngestionRun.status == "SUCCESS",
                    IngestionRun.started_at >= today_ist_start,
                )
                .count()
            )
            max_q = max(1, int(getattr(settings, "ADZUNA_MAX_QUERIES_PER_RUN", 1)))
            budget = max(1, int(getattr(settings, "ADZUNA_DAILY_CALL_BUDGET", 1)))
            est_calls_today = today_runs * max_q
            if est_calls_today + min(len(query_plan), max_q) > budget:
                summary["sources"].append({
                    "source": "adzuna",
                    "status": "SKIPPED_QUOTA",
                    "reason": f"Daily call budget reached ({est_calls_today}/{budget})",
                })
                continue

            min_interval_hours = max(0, int(getattr(settings, "ADZUNA_MIN_INTERVAL_HOURS", 168)))
            if min_interval_hours > 0:
                cutoff = now - datetime.timedelta(hours=min_interval_hours)
                recent_success = (
                    db.query(IngestionRun)
                    .filter(
                        IngestionRun.source == "adzuna",
                        IngestionRun.status == "SUCCESS",
                        IngestionRun.started_at >= cutoff,
                    )
                    .order_by(IngestionRun.started_at.desc())
                    .first()
                )
                if recent_success is not None:
                    summary["sources"].append({
                        "source": "adzuna",
                        "status": "SKIPPED_COOLDOWN",
                        "reason": f"Weekly cooldown active ({min_interval_hours}h between Adzuna calls)",
                    })
                    continue

        run = IngestionRun(
            id=f"ing_{src.name}_{uuid.uuid4().hex[:10]}",
            source=src.name,
            started_at=_utcnow_naive(),
            status="RUNNING",
        )
        db.add(run)
        db.commit()

        fetched = inserted = updated = deactivated = 0
        seen_ids: set[str] = set()
        try:
            raw_jobs = src.fetch(query_plan)
            fetched = len(raw_jobs)

            # Queries for overlapping aliases and cities frequently return the same ID.
            unique = {}
            for raw in raw_jobs:
                previous = unique.get(raw.canonical_id)
                if previous is None or _richness_score(raw) > _richness_score(previous):
                    unique[raw.canonical_id] = raw
            for raw in unique.values():
                skills = _extract_skills_from_raw(raw)
                mapping = map_role_family(raw.title, skills, families)
                cid = raw.canonical_id
                seen_ids.add(cid)

                existing = db.query(JobPosting).filter(JobPosting.id == cid).first()
                if existing is None:
                    # Cross-source near-duplicate check via content_hash (keep richer record)
                    dup = (
                        db.query(JobPosting)
                        .filter(
                            JobPosting.content_hash == raw.content_hash,
                            JobPosting.is_active == True,  # noqa: E712
                        )
                        .first()
                    )
                    if dup is not None and _richness_score(raw) <= _existing_richness(dup):
                        dup.last_seen_at = now
                        dup.missed_runs = 0
                        updated += 1
                        continue
                    elif dup is not None:
                        dup.is_active = False

                    row = JobPosting(
                        id=cid,
                        source=raw.source,
                        external_id=raw.external_id[:128],
                        title=raw.title[:255],
                        normalized_title=raw.normalized_title[:255],
                        company=raw.company[:255],
                        location_city=raw.location_city,
                        location_state=None,
                        country=raw.country[:16],
                        work_mode=raw.work_mode[:32],
                        level=raw.level,
                        role_family_id=mapping.role_family_id,
                        mapping_score=mapping.score,
                        mapping_method=mapping.method,
                        skills_json=skills,
                        salary_min=raw.salary_min,
                        salary_max=raw.salary_max,
                        salary_currency=raw.salary_currency,
                        vacancies_stated=raw.vacancies_stated,
                        apply_url=raw.apply_url[:1024],
                        description_excerpt=raw.description_excerpt,
                        posted_at=raw.posted_at,
                        first_seen_at=now,
                        last_seen_at=now,
                        missed_runs=0,
                        is_active=True,
                        content_hash=raw.content_hash,
                    )
                    db.add(row)
                    inserted += 1
                else:
                    existing.title = raw.title[:255]
                    existing.normalized_title = raw.normalized_title[:255]
                    existing.company = raw.company[:255]
                    existing.location_city = raw.location_city
                    existing.work_mode = raw.work_mode[:32]
                    existing.level = raw.level
                    existing.role_family_id = mapping.role_family_id
                    existing.mapping_score = mapping.score
                    existing.mapping_method = mapping.method
                    existing.skills_json = skills
                    if raw.salary_min is not None:
                        existing.salary_min = raw.salary_min
                    if raw.salary_max is not None:
                        existing.salary_max = raw.salary_max
                    if raw.salary_currency:
                        existing.salary_currency = raw.salary_currency
                    if raw.vacancies_stated is not None:
                        existing.vacancies_stated = raw.vacancies_stated
                    existing.apply_url = raw.apply_url[:1024]
                    existing.description_excerpt = raw.description_excerpt
                    existing.last_seen_at = now
                    existing.missed_runs = 0
                    existing.is_active = True
                    existing.content_hash = raw.content_hash
                    updated += 1

            # Deactivate postings unseen for >= missed_limit runs OR older than expiry_days
            active_for_src = (
                db.query(JobPosting)
                .filter(JobPosting.source == src.name, JobPosting.is_active == True)  # noqa: E712
                .all()
            )
            for row in active_for_src:
                if row.id in seen_ids:
                    continue
                row.missed_runs = int(row.missed_runs or 0) + 1
                is_old = (row.posted_at is not None and row.posted_at < expiry_cutoff) or (row.first_seen_at < expiry_cutoff)
                if row.missed_runs >= missed_limit or is_old:
                    row.is_active = False
                    deactivated += 1

            run.status = "SUCCESS"
            run.fetched = fetched
            run.inserted = inserted
            run.updated = updated
            run.deactivated = deactivated
            run.api_reported_total = src.last_reported_total
            run.finished_at = _utcnow_naive()
            db.commit()

            summary["total_fetched"] += fetched
            summary["total_inserted"] += inserted
            summary["total_updated"] += updated
            summary["total_deactivated"] += deactivated
            summary["sources"].append({
                "source": src.name,
                "status": "SUCCESS",
                "fetched": fetched,
                "inserted": inserted,
                "updated": updated,
                "deactivated": deactivated,
                "api_reported_total": src.last_reported_total,
            })
        except Exception as exc:
            db.rollback()
            error = src.last_error or provider_error(exc)
            run_row = db.query(IngestionRun).filter(IngestionRun.id == run.id).first()
            if run_row is not None:
                run_row.status = "FAILED"
                run_row.error = error
                run_row.finished_at = _utcnow_naive()
                db.commit()
            summary["sources"].append({
                "source": src.name,
                "status": "FAILED",
                "error": error,
            })
            logger.warning("Ingestion source '%s' failed: %s", src.name, error)

    rebuild_role_market_stats(db)
    summary["finished_at"] = _utcnow_naive().isoformat()
    clear_market_cache()
    return summary


def _compute_stats_row(
    role_family_id: str,
    city: Optional[str],
    postings: List[JobPosting],
    now: datetime.datetime,
) -> RoleMarketStats:
    seven_days_ago = now - datetime.timedelta(days=7)
    new_7d = sum(1 for p in postings if (p.posted_at or p.first_seen_at) >= seven_days_ago)

    comp_counts = collections.Counter(p.company for p in postings if p.company and p.company.lower() != "unknown")
    skill_counts = collections.Counter(s for p in postings for s in (p.skills_json or []))
    level_counts = collections.Counter((p.level or "Unspecified") for p in postings)
    source_counts = collections.Counter(p.source for p in postings)
    city_counts = collections.Counter((p.location_city or "Remote / Unspecified") for p in postings)

    # Prefer INR salaries when computing median salary, else compute over most common currency
    inr_mids = []
    other_by_curr: Dict[str, List[float]] = {}
    for p in postings:
        if p.salary_min is not None or p.salary_max is not None:
            lo = p.salary_min if p.salary_min is not None else p.salary_max
            hi = p.salary_max if p.salary_max is not None else p.salary_min
            mid = (float(lo) + float(hi)) / 2.0
            curr = (p.salary_currency or "INR").upper()
            if curr == "INR":
                inr_mids.append(mid)
            else:
                other_by_curr.setdefault(curr, []).append(mid)

    median_sal = None
    sal_curr = None
    if inr_mids:
        median_sal = round(float(statistics.median(inr_mids)), 2)
        sal_curr = "INR"
    elif other_by_curr:
        top_curr, vals = max(other_by_curr.items(), key=lambda kv: len(kv[1]))
        median_sal = round(float(statistics.median(vals)), 2)
        sal_curr = top_curr

    city_key = city if city else "ALL"
    return RoleMarketStats(
        id=f"{role_family_id}:{city_key}:30d",
        role_family_id=role_family_id,
        city=city,
        window="30d",
        open_postings=len(postings),
        api_reported_total=None,
        count_basis="db_active_postings",
        new_last_7d=new_7d,
        top_companies_json=[{"name": name, "count": cnt} for name, cnt in comp_counts.most_common(10)],
        top_skills_json=[{"name": name, "count": cnt} for name, cnt in skill_counts.most_common(15)],
        level_split_json=dict(level_counts),
        source_breakdown_json=dict(source_counts),
        city_breakdown_json=dict(city_counts.most_common(12)),
        median_salary=median_sal,
        salary_currency=sal_curr,
        computed_at=now,
    )


def rebuild_role_market_stats(db: Session) -> int:
    """Recompute role_market_stats from currently active, mapped job_postings rows."""
    now = _utcnow_naive()
    active_postings = (
        db.query(JobPosting)
        .filter(JobPosting.is_active == True, JobPosting.role_family_id.isnot(None))  # noqa: E712
        .all()
    )

    by_family: Dict[str, List[JobPosting]] = collections.defaultdict(list)
    by_family_city: Dict[Tuple[str, str], List[JobPosting]] = collections.defaultdict(list)
    for p in active_postings:
        by_family[p.role_family_id].append(p)
        if p.location_city:
            by_family_city[(p.role_family_id, p.location_city)].append(p)

    # Replace cleanly inside one transaction
    db.query(RoleMarketStats).delete(synchronize_session=False)
    created = 0
    all_families = db.query(RoleFamily).filter(RoleFamily.is_active == True).all()  # noqa: E712
    for fam in all_families:
        posts = by_family.get(fam.id, [])
        db.add(_compute_stats_row(fam.id, None, posts, now))
        created += 1

    for (fid, city), posts in by_family_city.items():
        db.add(_compute_stats_row(fid, city, posts, now))
        created += 1

    db.commit()
    clear_market_cache()
    return created


def log_unmet_role_demand(db: Session, role_family_id: str) -> None:
    """Increment view counter for unsupported role families to guide Q&A bank expansion."""
    try:
        row = db.query(UnmetRoleDemand).filter(UnmetRoleDemand.role_family_id == role_family_id).first()
        now = _utcnow_naive()
        if row is None:
            db.add(UnmetRoleDemand(role_family_id=role_family_id, views_count=1, last_viewed_at=now))
        else:
            row.views_count = int(row.views_count or 0) + 1
            row.last_viewed_at = now
        db.commit()
    except Exception:
        db.rollback()


def get_data_freshness(db: Session) -> Dict[str, Any]:
    last_ok = (
        db.query(IngestionRun)
        .filter(IngestionRun.status == "SUCCESS")
        .order_by(IngestionRun.finished_at.desc())
        .first()
    )
    active_sources = [
        r[0]
        for r in db.query(IngestionRun.source)
        .filter(IngestionRun.status == "SUCCESS")
        .distinct()
        .all()
    ]
    stale_hours = int(getattr(settings, "MARKET_STALE_HOURS", 24))
    data_as_of = last_ok.finished_at.isoformat() + "Z" if last_ok and last_ok.finished_at else None
    is_stale = True
    if last_ok and last_ok.finished_at:
        age_sec = (_utcnow_naive() - last_ok.finished_at).total_seconds()
        is_stale = age_sec > (stale_hours * 3600)
    return {
        "data_as_of": data_as_of,
        "sources": sorted(active_sources),
        "is_stale": is_stale,
    }


def get_market_roles(
    db: Session,
    *,
    city: Optional[str] = None,
    level: Optional[str] = None,
    q: Optional[str] = None,
) -> Dict[str, Any]:
    """DB-only read of role families with real open_postings counts and coverage flags."""
    families = db.query(RoleFamily).filter(RoleFamily.is_active == True).all()  # noqa: E712
    city_filter = (city or "").strip() or None
    stats_rows = (
        db.query(RoleMarketStats)
        .filter(func.lower(RoleMarketStats.city) == city_filter.lower() if city_filter else RoleMarketStats.city.is_(None))
        .all()
    )
    stats_map = {s.role_family_id: s for s in stats_rows}
    freshness = get_data_freshness(db)

    query_low = (q or "").strip().lower()
    level_low = (level or "").strip().lower()
    if level_low:
        query = db.query(JobPosting).filter(
            JobPosting.is_active.is_(True),
            JobPosting.role_family_id.isnot(None),
            func.lower(JobPosting.level).contains(level_low, autoescape=True),
        )
        if city_filter:
            query = query.filter(func.lower(JobPosting.location_city) == city_filter.lower())
        grouped = collections.defaultdict(list)
        for posting in query:
            grouped[posting.role_family_id].append(posting)
        now = _utcnow_naive()
        stats_map = {slug: _compute_stats_row(slug, city_filter, rows, now) for slug, rows in grouped.items()}

    results = []
    for fam in families:
        if level_low and level_low not in [str(lv).lower() for lv in (fam.seniority_levels_json or [])]:
            continue
        if query_low:
            hay = " ".join([fam.display_name, fam.id] + list(fam.aliases_json or [])).lower()
            if query_low not in hay:
                continue
        st = stats_map.get(fam.id)
        results.append({
            "id": fam.id,
            "display_name": fam.display_name,
            "description": fam.description,
            "aliases": fam.aliases_json or [],
            "skills_required": fam.skills_required_json or [],
            "skills_preferred": fam.skills_preferred_json or [],
            "question_domains": fam.question_domains_json or [],
            "seniority_levels": fam.seniority_levels_json or [],
            "coverage_questions": fam.coverage_questions,
            "interview_supported": fam.interview_supported,
            "open_postings": st.open_postings if st else 0,
            "count_basis": st.count_basis if st else "db_active_postings",
            "new_last_7d": st.new_last_7d if st else 0,
            "median_salary": st.median_salary if st else None,
            "salary_currency": st.salary_currency if st else None,
            "top_skills": (st.top_skills_json or [])[:5] if st else [],
            "data_as_of": freshness["data_as_of"],
        })

    results.sort(key=lambda r: (-r["open_postings"], not r["interview_supported"], r["display_name"]))
    sources_enabled = any(s.is_enabled() for s in get_default_job_sources())
    total_postings = sum(int(r["open_postings"] or 0) for r in results)
    market_data_available = bool(freshness["data_as_of"] is not None or total_postings > 0)
    payload = {
        "roles": results,
        "city": city_filter or "All India / Global",
        "data_as_of": freshness["data_as_of"],
        "sources": freshness["sources"],
        "sources_enabled": sources_enabled,
        "market_data_available": market_data_available,
        "adzuna_publishing_enabled": bool(getattr(settings, "ADZUNA_PUBLISHING_ENABLED", False)),
        "is_stale": freshness["is_stale"],
        "attribution": {
            "adzuna": {"label": "Adzuna", "url": "https://www.adzuna.in", "min_logo_width_px": 116, "min_logo_height_px": 23},
        },
    }
    return payload


def get_market_role_detail(db: Session, role_family_id: str) -> Optional[Dict[str, Any]]:
    fam = db.query(RoleFamily).filter(RoleFamily.id == role_family_id, RoleFamily.is_active == True).first()  # noqa: E712
    if fam is None:
        return None
    if not fam.interview_supported:
        log_unmet_role_demand(db, fam.id)

    st = (
        db.query(RoleMarketStats)
        .filter(RoleMarketStats.role_family_id == fam.id, RoleMarketStats.city.is_(None))
        .first()
    )
    freshness = get_data_freshness(db)
    detail = {
        "id": fam.id,
        "display_name": fam.display_name,
        "description": fam.description,
        "aliases": fam.aliases_json or [],
        "skills_required": fam.skills_required_json or [],
        "skills_preferred": fam.skills_preferred_json or [],
        "question_domains": fam.question_domains_json or [],
        "seniority_levels": fam.seniority_levels_json or [],
        "coverage_questions": fam.coverage_questions,
        "interview_supported": fam.interview_supported,
        "open_postings": st.open_postings if st else 0,
        "count_basis": st.count_basis if st else "db_active_postings",
        "new_last_7d": st.new_last_7d if st else 0,
        "median_salary": st.median_salary if st else None,
        "salary_currency": st.salary_currency if st else None,
        "top_companies": st.top_companies_json if st else [],
        "top_skills": st.top_skills_json if st else [],
        "level_split": st.level_split_json if st else {},
        "source_breakdown": st.source_breakdown_json if st else {},
        "city_breakdown": st.city_breakdown_json if st else {},
        "computed_at": st.computed_at.isoformat() if st and st.computed_at else None,
        "data_as_of": freshness["data_as_of"],
        "sources": freshness["sources"],
        "sources_enabled": any(s.is_enabled() for s in get_default_job_sources()),
        "market_data_available": bool(freshness["data_as_of"] is not None or (st and st.open_postings > 0)),
        "is_stale": freshness["is_stale"],
    }
    return detail


def get_market_role_postings(
    db: Session,
    role_family_id: str,
    *,
    city: Optional[str] = None,
    work_mode: Optional[str] = None,
    level: Optional[str] = None,
    source: Optional[str] = None,
    query: Optional[str] = None,
    has_salary: bool = False,
    min_salary: Optional[float] = None,
    sort: str = "newest",
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    from sqlalchemy import case

    q = db.query(JobPosting).filter(
        JobPosting.is_active == True,  # noqa: E712
        JobPosting.role_family_id == role_family_id,
    )
    if city:
        q = q.filter(func.lower(JobPosting.location_city) == city.strip().lower())
    if work_mode:
        q = q.filter(func.lower(JobPosting.work_mode) == work_mode.strip().lower())
    if level:
        q = q.filter(func.lower(JobPosting.level).contains(level.strip().lower(), autoescape=True))
    if source and source.strip().lower() != "all":
        q = q.filter(func.lower(JobPosting.source) == source.strip().lower())
    if query and query.strip():
        needle = query.strip().lower()
        q = q.filter(
            func.lower(JobPosting.title).contains(needle, autoescape=True)
            | func.lower(JobPosting.company).contains(needle, autoescape=True)
            | func.lower(func.coalesce(JobPosting.location_city, "")).contains(needle, autoescape=True)
            | func.lower(func.coalesce(JobPosting.description_excerpt, "")).contains(needle, autoescape=True)
        )
    if has_salary:
        q = q.filter((JobPosting.salary_max > 0) | (JobPosting.salary_min > 0))
    if isinstance(min_salary, (int, float)) and min_salary > 0:
        q = q.filter((JobPosting.salary_max >= min_salary) | (JobPosting.salary_min >= min_salary))

    sort_key = (sort or "newest").strip().lower()
    if sort_key == "salary_desc":
        sal_val = func.coalesce(JobPosting.salary_max, JobPosting.salary_min)
        q = q.order_by(case((sal_val.is_(None), 1), else_=0), sal_val.desc(), JobPosting.last_seen_at.desc())
    elif sort_key == "salary_asc":
        sal_val = func.coalesce(JobPosting.salary_min, JobPosting.salary_max)
        q = q.order_by(case((sal_val.is_(None), 1), else_=0), sal_val.asc(), JobPosting.last_seen_at.desc())
    elif sort_key == "company":
        q = q.order_by(func.lower(JobPosting.company).asc(), JobPosting.last_seen_at.desc())
    elif sort_key == "title":
        q = q.order_by(func.lower(JobPosting.title).asc(), JobPosting.last_seen_at.desc())
    else:
        q = q.order_by(JobPosting.last_seen_at.desc(), JobPosting.posted_at.desc())

    total = q.count()
    offset = (max(1, page) - 1) * page_size
    rows = q.offset(offset).limit(page_size).all()
    items = [
        {
            "id": r.id,
            "source": r.source,
            "title": r.title,
            "company": r.company,
            "location_city": r.location_city,
            "country": r.country,
            "work_mode": r.work_mode,
            "level": r.level,
            "skills": r.skills_json or [],
            "salary_min": r.salary_min,
            "salary_max": r.salary_max,
            "salary_currency": r.salary_currency,
            "vacancies_stated": r.vacancies_stated,
            "apply_url": r.apply_url,
            "description_excerpt": r.description_excerpt,
            "posted_at": r.posted_at.isoformat() if r.posted_at else None,
            "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None,
            "mapping_score": r.mapping_score,
            "mapping_method": r.mapping_method,
        }
        for r in rows
    ]
    return {
        "items": items,
        "total": total,
        "page": max(1, page),
        "page_size": page_size,
        "attribution": {"adzuna_url": "https://www.adzuna.in"},
    }


def get_trending_skills(db: Session, *, limit: int = 25) -> Dict[str, Any]:
    cutoff = _utcnow_naive() - datetime.timedelta(days=30)
    rows = (
        db.query(JobPosting.skills_json)
        .filter(JobPosting.is_active == True, JobPosting.last_seen_at >= cutoff)  # noqa: E712
        .all()
    )
    counts = collections.Counter(s for (skills,) in rows for s in (skills or []))
    freshness = get_data_freshness(db)
    payload = {
        "window": "30d",
        "postings_analyzed": len(rows),
        "skills": [{"name": k, "postings": v} for k, v in counts.most_common(limit)],
        "data_as_of": freshness["data_as_of"],
        "is_stale": freshness["is_stale"],
    }
    return payload


def get_market_status(db: Session) -> Dict[str, Any]:
    """Admin diagnostic view of ingestion runs, active/mapped counts, and unmet demand."""
    recent_runs = (
        db.query(IngestionRun)
        .order_by(IngestionRun.started_at.desc())
        .limit(30)
        .all()
    )
    latest_by_source: Dict[str, Any] = {}
    for r in recent_runs:
        if r.source not in latest_by_source:
            latest_by_source[r.source] = {
                "id": r.id,
                "source": r.source,
                "status": r.status,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "fetched": r.fetched,
                "inserted": r.inserted,
                "updated": r.updated,
                "deactivated": r.deactivated,
                "api_reported_total": r.api_reported_total,
                "error": r.error,
            }

    total_active = db.query(JobPosting).filter(JobPosting.is_active == True).count()  # noqa: E712
    total_mapped = (
        db.query(JobPosting)
        .filter(JobPosting.is_active == True, JobPosting.role_family_id.isnot(None))  # noqa: E712
        .count()
    )
    unmet = (
        db.query(UnmetRoleDemand)
        .order_by(UnmetRoleDemand.views_count.desc())
        .limit(10)
        .all()
    )
    freshness = get_data_freshness(db)
    return {
        "total_active_postings": total_active,
        "total_mapped_postings": total_mapped,
        "mapping_rate_pct": round((total_mapped / total_active) * 100.0, 1) if total_active else 0.0,
        "latest_by_source": latest_by_source,
        "unmet_demand": [
            {"role_family_id": u.role_family_id, "views_count": u.views_count, "last_viewed_at": u.last_viewed_at.isoformat()}
            for u in unmet
        ],
        "data_as_of": freshness["data_as_of"],
        "is_stale": freshness["is_stale"],
    }
