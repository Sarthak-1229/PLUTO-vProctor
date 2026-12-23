"""Regression test suite verifying fixes from the comprehensive project audit."""
from __future__ import annotations

import inspect
import io
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.db.bootstrap import _seed_default_users
from backend.app.db.database import SessionLocal
from backend.app.db.models import InterviewSession, Job, Question, SessionQuestion
from backend.app.main import app
from backend.app.pipelines.asr.groq_whisper_provider import (
    GroqWhisperASRProvider,
    is_whisper_hallucination,
)
from backend.app.pipelines.asr.registry import clear_asr_provider_cache, get_asr_provider
from backend.app.routers import admin_rooms
from backend.app.services.job_recommendation_service import _skill_matches
from backend.app.services.report_service import (
    build_domain_and_skill_breakdowns,
    report_service,
    score_warmup_intro,
)
from backend.app.services.resume_service import resume_service
from backend.app.services.roadmap_service import roadmap_service
from backend.app.services.storage_service import StorageService


client = TestClient(app)


def _make_fake_docx_without_document_xml() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("random.txt", "not a docx document")
    return buf.getvalue()


def test_random_non_resume_files_rejected_on_screen_endpoint():
    """Random text, invoices, source code, JSON, and fake DOCX files must return 400."""
    cases = [
        ("notes.txt", b"Hello world this is just my grocery list with apples bananas milk and bread.", "text/plain"),
        (
            "invoice.txt",
            b"TAX INVOICE\nInvoice #: INV-2026-99\nBill To: Acme Corp\nSubtotal: $500.00\nAmount Due: $590.00\nPayment Receipt",
            "text/plain",
        ),
        (
            "script.txt",
            b"import os\nfrom sys import path\ndef main():\n    x = 1\n    return x\nclass Foo:\n    pass\n",
            "text/plain",
        ),
        ("data.txt", b'{"foo": "bar", "items": [1, 2, 3], "name": "not a resume"}', "text/plain"),
        (
            "fake.docx",
            _make_fake_docx_without_document_xml(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ]
    for fname, payload, mime in cases:
        res = client.post(
            "/api/resume/screen",
            data={"job_id": "cybersecurity-analyst"},
            files={"file": (fname, payload, mime)},
        )
        assert res.status_code == 400, f"Expected 400 for {fname}, got {res.status_code}: {res.text}"


def test_fuzzy_skill_matching_avoids_short_english_word_false_positives():
    """Short words like best/just/code/cash/part must not match REST/Rust/Node/Bash/Dart."""
    text = "I always try my best and just write clean code for cash and take part in discussions."
    skills = resume_service.extract_skills(text)
    for bad in ("REST", "REST API", "Rust", "Node", "Node.js", "Bash", "Dart"):
        assert bad not in skills, f"False positive skill detected: {bad} in {skills}"


def test_calculate_fit_awards_zero_on_empty_or_invalid_resume():
    """Empty or unrelated resumes must never receive free points (~42%)."""
    job_dict = {
        "required_skills": ["Python", "SQL"],
        "preferred_skills": [],
        "min_experience_years": 0,
        "education_levels": ["Bachelor"],
        "pass_threshold": 0.55,
    }
    invalid_parsed = {
        "raw_text": "hello random text",
        "is_valid_resume": False,
        "invalid_resume_reason": "Not a resume",
        "skills": [],
        "experience_years": 0.0,
        "education": {"degree": "None", "rank": 0},
    }
    fit_invalid = resume_service.calculate_fit(invalid_parsed, job_dict)
    assert fit_invalid["fit_score"] == 0.0
    assert fit_invalid["ml_probability"] == 0.0
    assert fit_invalid["status"] == "REJECTED"

    # Valid resume structure but zero matched skills and no degree on fresher job
    no_match_parsed = {
        "raw_text": "Name\nemail@example.com\nSummary: Culinary chef specializing in baking.",
        "is_valid_resume": True,
        "skills": [],
        "experience_years": 0.0,
        "education": {"degree": "None", "rank": 0},
    }
    fit_nomatch = resume_service.calculate_fit(no_match_parsed, job_dict)
    assert fit_nomatch["fit_score"] == 0.0
    assert fit_nomatch["ml_probability"] == 0.0
    assert fit_nomatch["category_scores"] == {"skills": 0.0, "experience": 0.0, "education": 0.0}


def test_data_analyst_domain_and_skill_breakdown_and_pdf_generation():
    """Reports must include granular domain-wise and skill/factor knowledge breakdowns and valid PDF."""
    db = SessionLocal()
    try:
        job = db.query(Job).filter(Job.id == "job_fresher_data").first()
        assert job is not None

        q_breakdown = [
            {
                "order_index": 0,
                "is_warmup": True,
                "domain": "Introduction",
                "skills": [],
                "question": "Tell me about yourself.",
                "transcript": "I am a final year data analytics student experienced with SQL and Python dashboards.",
                "score": 82.0,
                "matched_keywords": ["sql", "python"],
                "missed_keywords": [],
            },
            {
                "order_index": 1,
                "is_warmup": False,
                "domain": "Databases",
                "skills": ["SQL", "Indexing"],
                "question": "Explain SQL joins and indexing.",
                "transcript": "Inner join returns matching rows and indexes speed up read queries using B-trees.",
                "score": 86.0,
                "matched_keywords": ["sql", "inner join", "index"],
                "missed_keywords": ["composite index"],
            },
            {
                "order_index": 2,
                "is_warmup": False,
                "domain": "Data Science/ML",
                "skills": ["Data Cleaning", "Python"],
                "question": "How do you handle missing data and outliers during data cleaning?",
                "transcript": "I check null values and drop rows.",
                "score": 38.0,
                "matched_keywords": ["null"],
                "missed_keywords": ["data cleaning", "imputation", "outliers"],
            },
        ]

        domains, skills = build_domain_and_skill_breakdowns(q_breakdown, job)
        domain_map = {d["domain"]: d for d in domains}
        assert "Databases" in domain_map
        assert "Data Science/ML" in domain_map
        assert domain_map["Databases"]["score"] == 86.0
        assert domain_map["Databases"]["mastery_level"] == "Strong"
        assert domain_map["Data Science/ML"]["score"] == 38.0
        assert domain_map["Data Science/ML"]["mastery_level"] == "Gap"
        assert "data cleaning" in domain_map["Data Science/ML"]["missed_keywords"]

        skill_names = {s["skill"].lower() for s in skills}
        assert "sql" in skill_names
        assert "python" in skill_names
        assert "data cleaning" in skill_names

        pdf_bytes = report_service.generate_pdf_report({
            "session_id": "sess_test_pdf",
            "candidate_name": "Test Analyst",
            "job_title": job.title,
            "company": job.company,
            "overall_score": 68.5,
            "grade": "C",
            "readiness_label": "Needs Practice",
            "category_scores": {
                "technical_depth": 62.0,
                "confidence_fluency": 75.0,
                "proctoring_integrity": 92.0,
                "resume_fit": 70.0,
            },
            "domain_breakdown": domains,
            "skill_breakdown": skills,
            "summary": {
                "executive_summary": "Solid SQL foundation; strengthen data cleaning concepts.",
                "strengths": ["Strong Databases score (86.0%)"],
                "weaknesses": ["Gap in Data Science/ML (38.0%)"],
                "concrete_tips": ["Review imputation and outlier handling."],
            },
            "questions_breakdown": q_breakdown,
        })
        assert pdf_bytes.startswith(b"%PDF")
        assert len(pdf_bytes) > 1500
    finally:
        db.close()


def test_warmup_intro_rejects_repetitive_spam():
    """Repetitive 4-word spam must not earn a flat 90 score."""
    spam = score_warmup_intro("test test test test")
    assert spam["overall_answer_score"] <= 20.0
    assert "communication_clarity" in spam["rubric_breakdown"]

    real = score_warmup_intro(
        "My name is Priya and I am a computer science graduate with experience building Python and SQL data pipelines "
        "during my internship projects for an analytics team."
    )
    assert real["overall_answer_score"] >= 65.0
    assert "communication_clarity" in real["rubric_breakdown"]


def test_default_weak_users_never_seeded_in_staging_or_production(monkeypatch):
    """Weak hardcoded demo passwords must never be seeded outside local development."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    db = SessionLocal()
    try:
        assert _seed_default_users(db) == 0
    finally:
        db.close()

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    db = SessionLocal()
    try:
        assert _seed_default_users(db) == 0
    finally:
        db.close()


def test_storage_service_caches_bucket_discovery(monkeypatch):
    """_get_sdk_bucket should cache list_buckets() instead of calling Zoho on every file op."""
    svc = StorageService()
    mock_bucket = MagicMock()
    mock_bucket._bucket_name = "pluto-storage"
    mock_bucket.bucket_domain = "https://pluto-storage.zohostratus.com"

    mock_stratus = MagicMock()
    mock_stratus.list_buckets.return_value = [mock_bucket]
    mock_stratus.bucket.return_value = mock_bucket

    mock_app = MagicMock()
    mock_app.config = {"environment": "development"}
    mock_app.stratus.return_value = mock_stratus

    monkeypatch.setattr("backend.app.services.storage_service.get_catalyst_app", lambda scope="admin": mock_app)
    svc._get_sdk_bucket()
    svc._get_sdk_bucket()
    svc._get_sdk_bucket()
    assert mock_stratus.list_buckets.call_count == 1


def test_asr_registry_reads_settings_and_selects_groq(monkeypatch):
    """Groq Whisper is gated OFF by default, and selected only when explicitly enabled."""
    clear_asr_provider_cache()
    monkeypatch.setattr(settings, "ASR_PROVIDER", "auto")
    monkeypatch.setattr(settings, "ASR_PROVIDER_ORDER", "deepgram,groq,faster_whisper")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "")
    monkeypatch.setattr(settings, "ASSEMBLYAI_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_key_123")
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.delenv("ASSEMBLYAI_API_KEY", raising=False)

    # Default: GROQ_WHISPER_ENABLED is False -> falls back to faster_whisper
    monkeypatch.setattr(settings, "GROQ_WHISPER_ENABLED", False)
    assert get_asr_provider().name == "faster_whisper"

    # Explicitly opted in -> selects Groq Whisper
    clear_asr_provider_cache()
    monkeypatch.setattr(settings, "GROQ_WHISPER_ENABLED", True)
    provider = get_asr_provider()
    assert isinstance(provider, GroqWhisperASRProvider)
    assert provider.name == "groq"
    assert provider.is_available() is True
    clear_asr_provider_cache()


def test_asr_registry_selects_zoho_quickml_stt_when_configured(monkeypatch):
    """ZohoQuickMLASRProvider is skipped for English by default and selectable for non-English or explicit preference."""
    from backend.app.pipelines.asr.zoho_quickml_provider import ZohoQuickMLASRProvider

    clear_asr_provider_cache()
    monkeypatch.setattr(settings, "ASR_PROVIDER", "auto")
    monkeypatch.setattr(settings, "ASR_PROVIDER_ORDER", "deepgram,zoho_quickml,faster_whisper")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_WHISPER_ENABLED", False)
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    monkeypatch.setattr(settings, "ASSEMBLYAI_API_KEY", "")
    monkeypatch.setattr(settings, "QML_PROJECT_ID", "73453000000046001")
    monkeypatch.setattr(settings, "QML_ORG_ID", "60088200944")
    monkeypatch.setattr(settings, "QML_STT_ACCESS_TOKEN", "1000.test_token")
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("ASSEMBLYAI_API_KEY", raising=False)

    # Skipped for English auto-selection
    assert get_asr_provider(language="en").name == "faster_whisper"

    # Selected for non-English audio
    clear_asr_provider_cache()
    provider = get_asr_provider(language="hi")
    assert isinstance(provider, ZohoQuickMLASRProvider)
    assert provider.name == "zoho_quickml"
    assert provider.is_available() is True
    clear_asr_provider_cache()


def test_whisper_hallucination_filter():
    assert is_whisper_hallucination("Thank you for watching!") is True
    assert is_whisper_hallucination("Please subscribe to the channel") is True
    assert is_whisper_hallucination("the the the the the the the") is True
    assert is_whisper_hallucination("We use composite B-tree indexes in PostgreSQL.") is False


def test_skill_matches_strict_word_boundaries():
    """Short skills like r/c/go/ai must never match substrings inside React/Cloud/Mongo."""
    assert _skill_matches({"r"}, "React") is False
    assert _skill_matches({"c"}, "Cloud Architecture") is False
    assert _skill_matches({"go"}, "MongoDB") is False
    assert _skill_matches({"python", "sql"}, "SQL") is True
    assert _skill_matches({"react"}, "React") is True


def test_roadmap_returns_zero_instead_of_fake_defaults_when_no_scores():
    db = SessionLocal()
    try:
        analytics = roadmap_service.get_candidate_analytics(db, "usr_nonexistent_test_id")
        assert analytics["average_score"] == 0.0
        assert analytics["skill_breakdown"] == {}
        roadmap = roadmap_service.generate_learning_roadmap(db, "usr_nonexistent_test_id")
        for m in roadmap["milestones"]:
            assert m["current_score"] == 0.0
    finally:
        db.close()


def test_admin_room_broadcast_endpoints_are_async():
    """Room control endpoints must be async so WebSocket snapshots actually broadcast."""
    for fn_name in (
        "start_room_endpoint",
        "pause_room_endpoint",
        "resume_room_endpoint",
        "advance_question_endpoint",
        "skip_question_endpoint",
        "reorder_questions_endpoint",
        "end_room_endpoint",
        "cancel_room_endpoint",
    ):
        fn = getattr(admin_rooms, fn_name)
        assert inspect.iscoroutinefunction(fn), f"{fn_name} must be async def"
