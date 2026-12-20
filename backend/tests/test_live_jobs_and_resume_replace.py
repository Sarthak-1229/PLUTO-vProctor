"""Tests for live open-source job fetching and atomic resume replace onboarding flow."""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.db.database import SessionLocal
from backend.app.db.models import ExternalJobPosting, Resume
from backend.app.main import app
from backend.app.services.external_jobs_service import (
    build_platform_search_links,
    get_live_external_jobs,
)

client = TestClient(app)


def _register_and_headers(prefix: str = "onboard"):
    email = f"{prefix}_{uuid.uuid4().hex[:8]}@example.com"
    res = client.post(
        "/api/auth/register",
        json={"email": email, "password": "StrongPassword!2026", "full_name": "Onboard Candidate"},
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    return res.json()["user"], {"Authorization": f"Bearer {token}"}


def test_resume_upload_auto_fills_profile_and_replace_overwrites_cleanly(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    user, headers = _register_and_headers("resreplace")

    first_resume = (
        b"Priya Nair\n"
        b"Email: priya.nair@example.com | Phone: +91 9876543210 | Pune\n"
        b"GitHub: https://github.com/priyanair\n"
        b"LinkedIn: https://linkedin.com/in/priyanair\n"
        b"Summary:\nJunior Data Analyst passionate about SQL and Python analytics.\n"
        b"Skills: Python, SQL\n"
        b"Experience:\nData Analyst Intern 2024 - 2025\n"
        b"Education:\nBachelor of Technology in Computer Science\n"
    )
    up1 = client.post(
        "/api/resumes/upload",
        headers=headers,
        files={"file": ("priya_v1.txt", first_resume, "text/plain")},
    )
    assert up1.status_code == 201, up1.text
    old_id = up1.json()["resume"]["id"]

    prof1 = client.get("/api/candidate/profile", headers=headers)
    assert prof1.status_code == 200
    p1 = prof1.json()["profile"]
    ar1 = prof1.json()["active_resume"]
    assert ar1 is not None and ar1["id"] == old_id
    assert "Python" in p1["technical_skills"]
    assert "SQL" in p1["technical_skills"]
    assert "9876543210" in (p1["phone"] or "")
    assert "pune" in (p1["location"] or "").lower()
    assert p1["portfolio_links"].get("github", "").startswith("https://github.com/priyanair")
    assert p1["portfolio_links"].get("linkedin", "").startswith("https://linkedin.com/in/priyanair")

    # Replacing with a random non-resume must return 400 and KEEP the existing active resume
    bad_rep = client.post(
        "/api/resumes/replace",
        headers=headers,
        files={"file": ("notes.txt", b"Hello this is just a random grocery list of milk bread eggs.", "text/plain")},
    )
    assert bad_rep.status_code == 400
    prof_still = client.get("/api/candidate/profile", headers=headers)
    assert prof_still.json()["active_resume"]["id"] == old_id

    # Replacing with an upgraded resume must remove old row and refresh skills/experience
    second_resume = (
        b"Priya Nair\n"
        b"Email: priya.nair@example.com | Phone: +91 9876543210 | Bengaluru\n"
        b"Summary:\nSenior Cloud Engineer specializing in Kubernetes and AWS.\n"
        b"Skills: AWS, Docker, Kubernetes, Python\n"
        b"Experience:\nCloud Engineer 2021 - 2026\n"
        b"Education:\nMaster of Technology in Computer Science\n"
    )
    up2 = client.post(
        "/api/resumes/replace",
        headers=headers,
        files={"file": ("priya_v2.txt", second_resume, "text/plain")},
    )
    assert up2.status_code == 200, up2.text
    assert up2.json()["replaced"] is True
    assert up2.json()["replaced_count"] >= 1
    new_id = up2.json()["resume"]["id"]
    assert new_id != old_id

    db = SessionLocal()
    try:
        rows = db.query(Resume).filter(Resume.user_id == user["id"]).all()
        assert len(rows) == 1
        assert rows[0].id == new_id
    finally:
        db.close()

    prof2 = client.get("/api/candidate/profile", headers=headers).json()["profile"]
    assert "Kubernetes" in prof2["technical_skills"]
    assert "Docker" in prof2["technical_skills"]
    assert prof2["education_level"] == "Master"
    assert prof2["experience_years"] >= 4.0
    assert "bengaluru" in (prof2["location"] or "").lower()


def test_live_external_jobs_fetch_cache_and_deep_links(monkeypatch):
    def _mock_fetch_remotive(_client):
        return [{
            "source": "remotive",
            "external_id": "998877",
            "title": "Junior Data Analyst (Python & SQL)",
            "company": "OpenData Labs",
            "location": "Remote / India",
            "work_mode": "Remote",
            "category": "Data",
            "level": "Entry / Fresher",
            "openings_count": 3,
            "salary_text": "$40k-$55k",
            "tags": ["Python", "SQL"],
            "apply_url": "https://remotive.com/remote-jobs/data/998877",
            "description_excerpt": "Analyze datasets using Python and SQL.",
            "published_at": "2026-12-20",
        }]

    monkeypatch.setattr("backend.app.services.external_jobs_service._fetch_arbeitnow", lambda c: [])
    monkeypatch.setattr("backend.app.services.external_jobs_service._fetch_remotive", _mock_fetch_remotive)
    monkeypatch.setattr("backend.app.services.external_jobs_service._fetch_jobicy", lambda c: [])
    monkeypatch.setattr("backend.app.services.external_jobs_service._fetch_themuse", lambda c: [])

    db = SessionLocal()
    try:
        payload = get_live_external_jobs(
            db,
            query="data",
            force_refresh=True,
            candidate_skills=["Python", "SQL"],
        )
        assert len(payload["jobs"]) >= 1
        top = payload["jobs"][0]
        assert top["source"] == "remotive"
        assert top["openings_label"] == "3 seats"
        assert top["match_score"] is not None and top["match_score"] >= 50.0
        assert top["interview_job_id"] is not None

        platforms = {lk["platform"] for lk in payload["external_search_links"]}
        assert "Naukri.com" in platforms
        assert "LinkedIn Jobs" in platforms
        assert "Internshala" in platforms

        saved = db.query(ExternalJobPosting).filter(ExternalJobPosting.id == "remotive_998877").first()
        assert saved is not None
    finally:
        db.close()

    links = build_platform_search_links("Data Analyst", ["SQL"])
    assert any("naukri.com" in lk["url"] for lk in links)
