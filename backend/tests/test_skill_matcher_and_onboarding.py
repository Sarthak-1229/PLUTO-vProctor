"""Tests for multi-word/synonym skill matching and mandatory onboarding status flags."""
from __future__ import annotations

from backend.app.services.resume_service import ResumeService
from backend.app.services.skill_matcher import skill_matches


def test_skill_matcher_handles_elaborated_and_synonym_phrases():
    assert skill_matches(["Building RESTful web services using FastAPI"], "REST API & Microservices") is True
    assert skill_matches(["PostgreSQL & relational database querying"], "SQL") is True
    assert skill_matches(["React.js hooks and JSX"], "React") is True
    assert skill_matches(["Object-Oriented Programming and SOLID principles"], "OOP & Design Patterns") is True
    assert skill_matches(["Container orchestration with k8s"], "Kubernetes") is True
    assert skill_matches(["Automated CI/CD pipelines via GitHub Actions"], "CI/CD") is True
    assert skill_matches(["End-to-end testing with Playwright and Pytest"], "QA & Test Automation") is True
    assert skill_matches(["Backend APIs with Node and Express"], "Node.js") is True
    assert skill_matches(["Data Structures and problem solving"], "Data Structures & Algorithms") is True


def test_skill_matcher_preserves_strict_word_boundaries():
    assert skill_matches(["r"], "React") is False
    assert skill_matches(["c"], "Cloud Architecture") is False
    assert skill_matches(["go"], "MongoDB") is False
    assert skill_matches(["ai"], "HTML") is False
    assert skill_matches(["os"], "PostgreSQL") is False


def test_calculate_fit_uses_synonym_skill_matching():
    svc = ResumeService()
    parsed = {
        "candidate_name": "Test Candidate",
        "raw_text": "Resume\nSkills\nPython, PostgreSQL, RESTful web services with FastAPI\nEducation\nB.Tech Computer Science",
        "is_valid_resume": True,
        "skills": ["Python", "PostgreSQL", "RESTful web services using FastAPI"],
        "experience_years": 1.0,
        "education": {"degree": "Bachelor", "rank": 2, "fields": ["Computer Science"]},
    }
    job = {
        "required_skills": ["Python", "SQL", "REST API & Microservices"],
        "preferred_skills": ["FastAPI", "Docker"],
        "min_experience_years": 0,
        "education_levels": ["Bachelor"],
        "pass_threshold": 0.65,
    }
    fit = svc.calculate_fit(parsed, job)
    assert set(fit["matched_required_skills"]) == {"Python", "SQL", "REST API & Microservices"}
    assert fit["missing_required_skills"] == []
    assert "FastAPI" in fit["matched_preferred_skills"]
    assert fit["fit_score"] >= 0.65


def test_candidate_profile_reports_onboarding_complete_requires_resume(monkeypatch):
    import uuid
    from fastapi.testclient import TestClient
    from backend.app.config import settings
    from backend.app.main import app
    from backend.app.services.security_service import reset_rate_limits

    reset_rate_limits()
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    email = f"onboard_{uuid.uuid4().hex[:8]}@example.com"
    with TestClient(app) as client:
        reg = client.post(
            "/api/auth/register",
            json={"email": email, "password": "StrongPassword#123", "full_name": "Onboard User"},
        )
        assert reg.status_code == 201, reg.text
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Saving profile WITHOUT an active resume keeps onboarding_complete=False
        upd = client.put(
            "/api/candidate/profile",
            headers=headers,
            json={"full_name": "Onboard User", "education_level": "Bachelor", "technical_skills": ["Python", "SQL"]},
        )
        assert upd.status_code == 200, upd.text
        body = upd.json()
        assert body["profile"]["profile_completed"] is True
        assert body["has_active_resume"] is False
        assert body["onboarding_complete"] is False

        # Uploading a valid resume flips has_active_resume=True and onboarding_complete=True
        resume_txt = (
            b"Onboard User\n"
            b"Summary\nBackend engineer building APIs.\n"
            b"Skills\nPython, PostgreSQL, REST APIs, Git\n"
            b"Education\nB.Tech Computer Science 2024\n"
            b"Experience\nJan 2024 - Dec 2024 Software Intern\n"
        )
        up = client.post(
            "/api/resumes/upload",
            headers=headers,
            files={"file": ("resume.txt", resume_txt, "text/plain")},
        )
        assert up.status_code in (200, 201), up.text

        prof = client.get("/api/candidate/profile", headers=headers)
        assert prof.status_code == 200, prof.text
        pbody = prof.json()
        assert pbody["has_active_resume"] is True
        assert pbody["onboarding_complete"] is True
    reset_rate_limits()
