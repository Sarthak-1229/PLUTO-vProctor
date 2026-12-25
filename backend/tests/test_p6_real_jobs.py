"""Tests for P6 real job-market integration (role mapper, ingestion, DB traceability, no-outbound-HTTP)."""
from __future__ import annotations

import datetime
import logging
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.db.database import Base, get_db
from backend.app.config import settings
from backend.app.db.models import (
    IngestionRun,
    InterviewSession,
    Job,
    JobPosting,
    ProcessingJob,
    Resume,
    RoleFamily,
    RoleMarketStats,
    UnmetRoleDemand,
    User,
)
from backend.app.main import app
from backend.app.services.authorization import get_current_user, get_user_when_auth_enabled
from backend.app.services.durable_job_queue import enqueue_market_ingest_job
from backend.app.services.job_sources import AdzunaIndiaSource, JoobleIndiaSource, JobSource, RawJob
from backend.app.services.market_service import (
    clear_market_cache,
    get_market_roles,
    get_market_status,
    ingest_market_jobs,
    sync_role_families_from_disk,
)
from backend.app.services.role_mapper import extract_vacancies_stated, map_role_family


@pytest.fixture()
def market_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    clear_market_cache()
    try:
        yield db
    finally:
        clear_market_cache()
        db.close()
        engine.dispose()


class _FakeJobSource(JobSource):
    def __init__(self, name: str, jobs: List[RawJob], should_fail: bool = False):
        super().__init__()
        self.name = name
        self._jobs = jobs
        self._should_fail = should_fail

    def is_enabled(self) -> bool:
        return True

    def _fetch_impl(self, client: httpx.Client, queries: List[Dict[str, str]]) -> List[RawJob]:
        if self._should_fail:
            raise RuntimeError(f"{self.name} upstream outage")
        return list(self._jobs)


def test_adzuna_requires_authorization_for_derived_statistics(monkeypatch):
    assert settings.ADZUNA_PUBLISHING_ENABLED is False
    for field in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        monkeypatch.setattr(settings, field, "fixture")
    monkeypatch.setattr(settings, "ADZUNA_PUBLISHING_ENABLED", False)
    src = AdzunaIndiaSource()
    assert not src.is_enabled()
    pol = src.source_attribution_policy()
    assert pol["url"] == "https://www.adzuna.in"
    assert pol["min_logo_width_px"] == 116 and pol["min_logo_height_px"] == 23


def test_adzuna_quota_budget_and_market_unavailable_flag(market_db, monkeypatch):
    sync_role_families_from_disk(market_db, mark_legacy_jobs=False)
    monkeypatch.setattr(settings, "ADZUNA_PUBLISHING_ENABLED", False)
    payload = get_market_roles(market_db)
    assert payload["market_data_available"] is False
    assert payload["adzuna_publishing_enabled"] is False

    # Quota guard skips Adzuna cleanly when today's call budget would be exceeded
    monkeypatch.setattr(settings, "ADZUNA_PUBLISHING_ENABLED", True)
    monkeypatch.setattr(settings, "ADZUNA_APP_ID", "id_fixture")
    monkeypatch.setattr(settings, "ADZUNA_APP_KEY", "key_fixture")
    monkeypatch.setattr(settings, "ADZUNA_MAX_QUERIES_PER_RUN", 10)
    monkeypatch.setattr(settings, "ADZUNA_DAILY_CALL_BUDGET", 10)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    market_db.add(IngestionRun(id="ing_prev_az", source="adzuna", started_at=now, finished_at=now, status="SUCCESS"))
    market_db.commit()

    res = ingest_market_jobs(
        market_db,
        sources=[AdzunaIndiaSource()],
        queries=[{"what": "python", "where": "India"}],
    )
    assert res["sources"][0]["status"] == "SKIPPED_QUOTA"


def test_adzuna_weekly_cooldown_guard_and_defaults(market_db, monkeypatch):
    """Default Adzuna settings cap usage to 1 call/week with max 50 results/call."""
    assert settings.ADZUNA_DAILY_CALL_BUDGET == 1
    assert settings.ADZUNA_MAX_QUERIES_PER_RUN == 1
    assert settings.ADZUNA_MIN_INTERVAL_HOURS == 168
    assert settings.ADZUNA_RESULTS_PER_PAGE == 50
    assert settings.MARKET_INGEST_INTERVAL_HOURS == 168

    monkeypatch.setattr(settings, "ADZUNA_PUBLISHING_ENABLED", True)
    monkeypatch.setattr(settings, "ADZUNA_APP_ID", "id_fixture")
    monkeypatch.setattr(settings, "ADZUNA_APP_KEY", "key_fixture")
    monkeypatch.setattr(settings, "ADZUNA_DAILY_CALL_BUDGET", 5)

    # Simulate a successful Adzuna call 2 days ago (within 168h cooldown)
    two_days_ago = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=2)
    market_db.add(IngestionRun(id="ing_prev_wk", source="adzuna", started_at=two_days_ago, finished_at=two_days_ago, status="SUCCESS"))
    market_db.commit()

    def _forbid_http(*args, **kwargs):
        raise AssertionError("Adzuna HTTP request must not run during weekly cooldown")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _forbid_http)
    res = ingest_market_jobs(
        market_db,
        sources=[AdzunaIndiaSource()],
        queries=[{"what": "software", "where": "India"}],
    )
    assert res["sources"][0]["status"] == "SKIPPED_COOLDOWN"


def test_postings_and_live_jobs_filters_and_sorting(market_db):
    from backend.app.services.external_jobs_service import get_live_external_jobs
    from backend.app.services.market_service import get_market_role_postings

    sync_role_families_from_disk(market_db, mark_legacy_jobs=False)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    rows = [
        JobPosting(
            id="p_1", source="adzuna", external_id="e1", title="Zeta Backend Engineer",
            normalized_title="zeta backend engineer", content_hash="h1_filter_test",
            company="BetaCorp", location_city="Bengaluru", country="IN", work_mode="Hybrid",
            level="Mid", role_family_id="backend-developer", skills_json=["Python", "SQL"],
            salary_min=1200000, salary_max=1800000, salary_currency="INR",
            apply_url="https://example.com/1", posted_at=now - datetime.timedelta(days=2),
            first_seen_at=now, last_seen_at=now, is_active=True,
        ),
        JobPosting(
            id="p_2", source="remotive", external_id="e2", title="Alpha Python Developer",
            normalized_title="alpha python developer", content_hash="h2_filter_test",
            company="AlphaCorp", location_city="Remote", country="GLOBAL", work_mode="Remote",
            level="Senior", role_family_id="backend-developer", skills_json=["Python"],
            salary_min=None, salary_max=None, salary_currency="USD",
            apply_url="https://example.com/2", posted_at=now - datetime.timedelta(days=1),
            first_seen_at=now, last_seen_at=now, is_active=True,
        ),
        JobPosting(
            id="p_3", source="adzuna", external_id="e3", title="Senior Backend Architect",
            normalized_title="senior backend architect", content_hash="h3_filter_test",
            company="GammaCorp", location_city="Pune", country="IN", work_mode="Onsite",
            level="Senior", role_family_id="backend-developer", skills_json=["Python", "Docker"],
            salary_min=2500000, salary_max=3500000, salary_currency="INR",
            apply_url="https://example.com/3", posted_at=now,
            first_seen_at=now, last_seen_at=now, is_active=True,
        ),
    ]
    market_db.add_all(rows)
    market_db.commit()

    # Role postings endpoint filters & NULL-last salary sorting
    sal_desc = get_market_role_postings(market_db, "backend-developer", sort="salary_desc")
    assert [x["id"] for x in sal_desc["items"]] == ["p_3", "p_1", "p_2"]

    only_sal = get_market_role_postings(market_db, "backend-developer", has_salary=True, min_salary=2000000)
    assert [x["id"] for x in only_sal["items"]] == ["p_3"]

    by_src = get_market_role_postings(market_db, "backend-developer", source="remotive", query="python")
    assert [x["id"] for x in by_src["items"]] == ["p_2"]

    by_comp = get_market_role_postings(market_db, "backend-developer", sort="company")
    assert [x["company"] for x in by_comp["items"]] == ["AlphaCorp", "BetaCorp", "GammaCorp"]

    # Live external jobs endpoint filters, salary text formatting & sorting
    live_sal = get_live_external_jobs(market_db, has_salary=True, sort="salary_desc")
    assert [x["id"] for x in live_sal["jobs"]] == ["p_3", "p_1"]
    assert live_sal["jobs"][0]["salary_text"] == "₹25.0 LPA – ₹35.0 LPA"

    live_lvl = get_live_external_jobs(market_db, level="Senior", location="Pune")
    assert [x["id"] for x in live_lvl["jobs"]] == ["p_3"]
    assert live_lvl["total_matched"] == 1


@pytest.mark.parametrize("source_type", [AdzunaIndiaSource, JoobleIndiaSource])
def test_provider_errors_do_not_expose_urls(market_db, monkeypatch, caplog, source_type):
    """HTTP request logs, persisted failures and admin diagnostics must omit credentials."""
    monkeypatch.setattr(settings, "ADZUNA_PUBLISHING_ENABLED", True)
    marker = "private-fixture-value"
    for field in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "JOOBLE_KEY"):
        monkeypatch.setattr(settings, field, marker)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request",
                        lambda self, request: httpx.Response(401, request=request))
    monkeypatch.setattr("backend.app.services.job_sources.time.sleep", lambda _s: None)
    source = source_type()
    with caplog.at_level(logging.INFO):
        result = ingest_market_jobs(market_db, sources=[source], queries=[{"what": "developer"}])
    last = get_market_status(market_db)["latest_by_source"][source.name]
    assert last["status"] == "FAILED" and "401" in last["error"]
    assert marker not in str((result, last, source.health(), caplog.text))


@pytest.mark.parametrize(
    "title,skills,expected,forbidden",
    [
        ("HTML Developer", ["HTML", "CSS"], "frontend-developer", "ml-engineer"),
        ("XML Integration Engineer", ["XML"], None, "ml-engineer"),
        ("Machine Learning Engineer", ["Python", "Machine Learning"], "ml-engineer", None),
        ("Sr. Python Backend Developer", ["Python", "SQL", "REST API & Microservices"], "backend-developer", None),
        ("Sales Manager", [], None, None),
        ("Data Entry Operator", [], None, "data-analyst"),
        ("SOC Analyst L1", ["SIEM"], "soc-analyst", None),
    ],
)
def test_role_mapper_required_cases(market_db, title, skills, expected, forbidden):
    sync_role_families_from_disk(market_db, mark_legacy_jobs=False)
    fams = [
        {
            "id": r.id,
            "display_name": r.display_name,
            "aliases": r.aliases_json or [],
            "skills_required": r.skills_required_json or [],
            "skills_preferred": r.skills_preferred_json or [],
        }
        for r in market_db.query(RoleFamily).all()
    ]
    res = map_role_family(title, skills, fams)
    if forbidden is not None:
        assert res.role_family_id != forbidden, f"{title} must not map to {forbidden}"
    assert res.role_family_id == expected, f"{title} mapped to {res.role_family_id} (score={res.score}, method={res.method})"


def test_vacancy_extraction_honest_bounds():
    assert extract_vacancies_stated("We have 12 openings in Bengaluru") == 12
    assert extract_vacancies_stated("Hiring for 5 vacancies immediately") == 5
    assert extract_vacancies_stated("Great benefits and remote flexibility") is None
    assert extract_vacancies_stated("99999 openings worldwide") is None


def test_sync_marks_legacy_jobs_and_gates_coverage(market_db):
    legacy_job = Job(id="job_sec_analyst", title="Fake Role", company="Aetheria Cloud Systems", is_legacy=False)
    market_db.add(legacy_job)
    market_db.commit()

    old_session = InterviewSession(id="sess_old_1", job_id="job_sec_analyst", candidate_name="Past User")
    market_db.add(old_session)
    market_db.commit()

    count = sync_role_families_from_disk(market_db, mark_legacy_jobs=True)
    assert count >= 20

    # Legacy job preserved for history, marked is_legacy=True
    refreshed_job = market_db.query(Job).filter(Job.id == "job_sec_analyst").first()
    assert refreshed_job is not None and refreshed_job.is_legacy is True
    assert market_db.query(InterviewSession).filter(InterviewSession.id == "sess_old_1").first() is not None

    # Dataset coverage gate: Bioinformatics has only 17 Qs in 1 domain -> unsupported
    bio = market_db.query(RoleFamily).filter(RoleFamily.id == "bioinformatics-analyst").first()
    assert bio is not None and bio.interview_supported is False
    # Backend & Cybersecurity -> supported
    be = market_db.query(RoleFamily).filter(RoleFamily.id == "backend-developer").first()
    assert be is not None and be.interview_supported is True and be.coverage_questions >= 40


def test_saved_resume_requires_supported_family_and_preserves_backing_job(market_db):
    from backend.app.core.errors import AppError
    from backend.app.services.resume_profile_service import create_interview_session_from_saved_resume

    db = market_db
    user = User(id="owner", email="owner@test.invalid", full_name="Owner", role="candidate", password_hash="x")
    db.add(user)
    db.add(Job(id="job_sec_analyst", title="Historical", company="Past", is_legacy=True))
    db.add(Resume(id="saved", user_id=user.id, original_filename="fixture.txt", storage_key="fixture",
                  mime_type="text/plain", file_size_bytes=1, sha256_hash="fixture"))
    db.commit()
    sync_role_families_from_disk(db)

    def start(role):
        return create_interview_session_from_saved_resume(db, resume_id="saved", user=user, job_id=role)

    result = start("backend-developer")
    session = db.get(InterviewSession, result["session_id"])
    assert session.role_family_id == "backend-developer"
    sync_role_families_from_disk(db)
    assert not session.job.is_legacy
    for role in ("job_sec_analyst", session.job_id, "bioinformatics-analyst"):
        with pytest.raises(AppError):
            start(role)
    assert db.query(InterviewSession).count() == 1


def test_source_isolation_dedupe_expiry_and_db_traceability(market_db, monkeypatch):
    sync_role_families_from_disk(market_db, mark_legacy_jobs=False)

    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    j1 = RawJob(
        source="adzuna",
        external_id="az_1",
        title="Sr. Python Backend Developer",
        company="Acme India",
        location_raw="Bangalore, Karnataka",
        country="IN",
        work_mode="Hybrid",
        level="Senior",
        apply_url="https://www.adzuna.in/details/1",
        description_excerpt="FastAPI PostgreSQL REST API microservices — 3 openings.",
        salary_min=1500000.0,
        salary_max=2200000.0,
        salary_currency="INR",
        tags=["Python", "SQL"],
        posted_at=now,
        vacancies_stated=3,
    )
    j2 = RawJob(
        source="adzuna",
        external_id="az_2",
        title="SOC Analyst L1",
        company="SecureOps",
        location_raw="Pune, Maharashtra",
        country="IN",
        work_mode="Onsite",
        level="Entry / Fresher",
        apply_url="https://www.adzuna.in/details/2",
        description_excerpt="SIEM alert triage and incident response.",
        tags=["SIEM"],
        posted_at=now,
    )
    j_dup = RawJob(
        source="jooble",
        external_id="jb_dup",
        title="Sr. Python Backend Developer",
        company="Acme India",
        location_raw="Bengaluru",
        country="IN",
        work_mode="Hybrid",
        level="Senior",
        apply_url="https://jooble.org/dup",
        description_excerpt="Short dup",
        tags=["Python"],
    )

    # First run: adzuna OK, jooble dup OK, arbeitnow FAILS
    summary = ingest_market_jobs(
        market_db,
        sources=[
            _FakeJobSource("adzuna", [j1, j2]),
            _FakeJobSource("jooble", [j_dup]),
            _FakeJobSource("arbeitnow", [], should_fail=True),
        ],
        queries=[],
    )
    assert summary["total_inserted"] == 2  # j_dup deduped cleanly against richer j1

    status = get_market_status(market_db)
    assert status["latest_by_source"]["adzuna"]["status"] == "SUCCESS"
    assert status["latest_by_source"]["arbeitnow"]["status"] == "FAILED"
    assert status["total_active_postings"] == 2
    assert status["total_mapped_postings"] == 2

    # Traceability check: open_postings == exact DB COUNT(*) of active rows
    roles_payload = get_market_roles(market_db)
    be_row = next(r for r in roles_payload["roles"] if r["id"] == "backend-developer")
    db_be_cnt = (
        market_db.query(JobPosting)
        .filter(JobPosting.is_active == True, JobPosting.role_family_id == "backend-developer")  # noqa: E712
        .count()
    )
    assert be_row["open_postings"] == db_be_cnt == 1

    # Expiry check: disable weekly cooldown so back-to-back mocked runs exercise missed-run expiry
    monkeypatch.setattr(settings, "ADZUNA_MIN_INTERVAL_HOURS", 0)
    monkeypatch.setattr(settings, "ADZUNA_DAILY_CALL_BUDGET", 10)
    # Run adzuna twice returning only j1 -> j2 misses 2 runs and deactivates
    ingest_market_jobs(market_db, sources=[_FakeJobSource("adzuna", [j1])], queries=[])
    assert market_db.query(JobPosting).filter(JobPosting.external_id == "az_2").first().is_active is True
    ingest_market_jobs(market_db, sources=[_FakeJobSource("adzuna", [j1])], queries=[])
    assert market_db.query(JobPosting).filter(JobPosting.external_id == "az_2").first().is_active is False


def test_concurrent_ingest_enqueues_are_unique_in_database(market_db):
    from sqlalchemy.exc import IntegrityError

    first = enqueue_market_ingest_job(market_db)
    market_db.add(ProcessingJob(id="second", kind="MARKET_INGEST", status="RETRYING"))
    with pytest.raises(IntegrityError):
        market_db.commit()
    market_db.rollback()
    first.status = "COMPLETED"
    market_db.commit()
    assert enqueue_market_ingest_job(market_db).id != first.id


def test_real_feed_outage_retains_last_good_data(market_db, monkeypatch):
    from backend.app.services.job_sources import get_default_job_sources

    source = next(s for s in get_default_job_sources() if s.name == "remotive")
    def block(self, request):
        raise httpx.ConnectError("simulated disconnect", request=request)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", block)
    result = ingest_market_jobs(market_db, sources=[source], queries=[])
    assert result["sources"][0]["status"] == "FAILED"
    assert get_market_status(market_db)["is_stale"]


def test_repeated_provider_ids_with_production_session_settings(market_db):
    market_db.autoflush = False
    job = RawJob("adzuna", "same", "Python Backend Developer", "Fixture", "Pune", "IN",
                 "Hybrid", "Senior", "https://fixture.invalid/", "Python SQL")
    result = ingest_market_jobs(market_db, sources=[_FakeJobSource("adzuna", [job, job])], queries=[])
    assert result["total_inserted"] == 1
    assert market_db.query(JobPosting).count() == 1
    assert sum(r["open_postings"] for r in get_market_roles(market_db, level="fresher")["roles"]) == 0


def test_market_reads_release_connections_before_serialization(market_db):
    import asyncio
    from backend.app.routers.market import list_market_roles, get_role_detail, list_role_postings, trending_skills

    sync_role_families_from_disk(market_db)
    opened = []
    def sessions():
        db = sessionmaker(bind=market_db.get_bind())()
        opened.append(db)
        return db

    for read in (
        lambda: list_market_roles(None, None, None, None, sessions),
        lambda: get_role_detail(None, "backend-developer", sessions),
        lambda: list_role_postings(
            None, "backend-developer", None, None, None,
            source=None, q=None, has_salary=False, min_salary=None, sort="newest",
            page=1, page_size=10, sessions=sessions,
        ),
        lambda: trending_skills(None, 10, sessions),
    ):
        assert asyncio.run(read()).status_code == 200
        assert not opened[-1].in_transaction()
        assert asyncio.run(read()).status_code == 200
    assert len(opened) == 4


def test_worker_does_not_complete_a_failed_ingestion(market_db, monkeypatch):
    from contextlib import nullcontext
    from backend import worker
    from backend.app.services import market_service

    job = enqueue_market_ingest_job(market_db)
    monkeypatch.setattr(worker, "SessionLocal", lambda: nullcontext(market_db))
    monkeypatch.setattr(market_service, "ingest_market_jobs", lambda db: {"sources": [{"status": "FAILED"}]})
    worker.process_claimed_job(job.id, None, worker_id="fixture", kind="MARKET_INGEST")
    market_db.refresh(job)
    assert job.status != "COMPLETED"
    assert job.last_error


def test_market_endpoints_never_call_outbound_http_and_queue_refresh(market_db, monkeypatch):
    sync_role_families_from_disk(market_db, mark_legacy_jobs=True)
    legacy = Job(id="legacy_only", title="Legacy Corp Role", company="OmniStack Platforms", is_legacy=True)
    market_db.add(legacy)
    admin = User(id="adm_p6", email="adm_p6@test.local", full_name="Admin", password_hash="x", role="admin", is_active=True)
    market_db.add(admin)
    market_db.commit()

    def _override_db():
        yield market_db

    from backend.app.routers.market import market_sessions
    factory = sessionmaker(bind=market_db.get_bind())
    app.dependency_overrides[market_sessions] = lambda: factory
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[get_user_when_auth_enabled] = lambda: admin

    # Count attempts even when the caller swallows network exceptions.
    attempts = []
    def block(self, request):
        attempts.append(request.url.host)
        raise httpx.ConnectError("outbound disabled", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", block)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", block)

    try:
        client = TestClient(app)

        # GET /api/jobs excludes legacy fictional jobs
        jobs_resp = client.get("/api/jobs")
        assert jobs_resp.status_code == 200
        ids = {j["id"] for j in jobs_resp.json()}
        assert "legacy_only" not in ids
        assert "backend-developer" in ids
        assert client.get("/api/jobs/search?q=OmniStack").json() == []
        assert client.get("/api/jobs/legacy_only").status_code == 404
        assert client.get("/api/jobs/backend-developer").status_code == 200
        assert client.post("/api/resume/upload", data={"job_id": "legacy_only"},
                           files={"file": ("old.txt", b"invalid", "text/plain")}).status_code == 404

        # Market reads succeed strictly from DB
        assert client.get("/api/market/roles").status_code == 200
        assert client.get("/api/market/roles/backend-developer").status_code == 200
        assert client.get("/api/market/roles/backend-developer/postings").status_code == 200
        assert client.get("/api/market/skills/trending").status_code == 200

        # Viewing unsupported role logs unmet_role_demand
        bio_resp = client.get("/api/market/roles/bioinformatics-analyst")
        assert bio_resp.status_code == 200
        assert market_db.query(UnmetRoleDemand).filter(UnmetRoleDemand.role_family_id == "bioinformatics-analyst").first().views_count == 1

        # start-for-role rejects unsupported role and accepts supported role
        bad_start = client.post("/api/interview/start-for-role", json={"role_family_id": "bioinformatics-analyst"})
        assert bad_start.status_code == 400
        ok_start = client.post("/api/interview/start-for-role", json={"role_family_id": "backend-developer"})
        assert ok_start.status_code == 200
        assert ok_start.json()["role_family_id"] == "backend-developer"

        # Admin refresh enqueues MARKET_INGEST job without calling HTTP inline
        ref_resp = client.post("/api/admin/market/refresh")
        assert ref_resp.status_code == 200
        body = ref_resp.json()
        assert body["status"] == "queued"
        assert body["kind"] == "MARKET_INGEST"
        pjob = market_db.query(ProcessingJob).filter(ProcessingJob.id == body["job_id"]).first()
        assert pjob is not None and pjob.session_id is None and pjob.kind == "MARKET_INGEST"

        # Calling enqueue again is idempotent (same job id)
        assert enqueue_market_ingest_job(market_db).id == pjob.id
        assert client.get("/api/jobs/live").status_code == 200
        assert client.get("/api/jobs/live?refresh=true").status_code == 200
        assert client.get("/api/jobs/recommendations").status_code == 200
        assert client.get("/api/market/status").status_code == 200
        health = client.get("/api/admin/health/detail")
        assert health.status_code == 200
        assert health.json()["market"]["failed_runs"] == 0
        legacy_refresh = client.post("/api/jobs/live/refresh")
        assert attempts == []
        assert legacy_refresh.json()["job_id"] == pjob.id
    finally:
        app.dependency_overrides.clear()
