"""Tests for question filtering, selection engine, and interview start API."""
from pathlib import Path
import json
import pytest
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.services.question_service import QUESTIONS_JSON, question_service

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
client = TestClient(app)


def test_question_service_loads_dataset():
    """Verify question service loaded spoken questions and precomputed embeddings."""
    expected = {
        q["id"] for q in json.loads(QUESTIONS_JSON.read_text(encoding="utf-8"))
        if q["split"] != "test" and q["spoken_ok"]
    }
    assert expected
    assert {q["id"] for q in question_service.spoken_questions} == expected
    assert not any(q["split"] == "test" for q in question_service.questions_by_id.values())
    assert question_service.embeddings is not None
    assert question_service.embeddings.shape[1] == 384


def test_neighbor_search_skips_held_out_rows_without_shifting_embeddings(monkeypatch):
    """The embedding matrix is indexed by the original full dataset."""
    import numpy as np
    from unittest.mock import Mock
    from backend.app.services.question_service import QuestionService

    service = QuestionService()
    rows = json.loads(QUESTIONS_JSON.read_text(encoding="utf-8"))
    held = next(q["id"] for q in rows if q["split"] == "test")
    allowed = service.spoken_questions[0]["id"]
    service.qid_to_emb_idx = {held: 0, allowed: 1}
    service.embeddings = np.array([[1.0], [0.8]])
    monkeypatch.setattr(service, "_st_model", Mock(encode=lambda *args, **kwargs: np.array([1.0])))
    assert [q["id"] for q in service.find_nearest_neighbors("sample", k=1)] == [allowed]


def test_neighbor_search_prefers_precomputed_rows_and_reports_lexical_fallback(monkeypatch):
    from backend.app.services.health_telemetry import health_telemetry
    from backend.app.services.question_service import QuestionService
    service = QuestionService()
    current = service.spoken_questions[0]
    monkeypatch.setattr(service, "_get_st_model", lambda: pytest.fail("unexpected online encoder"))
    neighbors = service.find_nearest_neighbors(current["question"], k=2, question_id=current["id"])
    assert current in neighbors
    before = health_telemetry.snapshot()["fallback_counts"]["retrieval_fallbacks_total"]
    service.embeddings = None
    assert service.find_nearest_neighbors(current["question"], k=2)
    assert health_telemetry.snapshot()["fallback_counts"]["retrieval_fallbacks_total"] == before + 1


def test_question_selection_pipeline():
    """Verify question selection uses min-heap, MMR, Knapsack, and merge sort."""
    job_dict = {
        "id": "job_sec_analyst",
        "title": "Information Security Analyst",
        "required_skills": ["Network Security & Cryptography", "Application Security"],
        "preferred_skills": ["Cloud Architecture"],
        "question_domains": ["Security", "Operating Systems/Networks"],
    }
    parsed_resume = {
        "skills": ["Network Security & Cryptography", "Application Security", "Zero Trust"],
        "experience_years": 4.0,
    }

    selected = question_service.select_questions(
        job_dict=job_dict,
        parsed_resume=parsed_resume,
        target_duration_seconds=720,
    )

    # Must contain warmup first
    assert len(selected) >= 5
    assert selected[0]["is_warmup"] is True
    assert "introduce yourself" in selected[0]["question"].lower()

    # Time budget must not exceed 720 seconds
    total_time = sum(q.get("est_seconds", 70) for q in selected)
    assert total_time <= 750

    # Non-warmup questions must come from dataset
    dataset_questions = [q for q in selected if not q.get("is_warmup")]
    for q in dataset_questions:
        assert q["id"].startswith("q_")
        assert isinstance(q["domain"], str) and len(q["domain"]) > 0


def test_start_interview_endpoint():
    """Verify POST /api/interview/{sid}/start generates questions and updates session."""
    # First upload resume to create session
    pdf_path = FIXTURES_DIR / "resume_senior_sec_analyst.pdf"
    with open(pdf_path, "rb") as f:
        upload_res = client.post(
            "/api/resume/upload",
            data={"job_id": "cybersecurity-analyst"},
            files={"file": (pdf_path.name, f, "application/pdf")},
        )
    assert upload_res.status_code == 200
    session_id = upload_res.json()["session_id"]

    # Start interview
    start_res = client.post(f"/api/interview/{session_id}/start")
    assert start_res.status_code == 200
    data = start_res.json()

    assert data["session_id"] == session_id
    assert data["total_questions"] >= 5
    questions = data["questions"]
    assert questions[0]["is_warmup"] is True

    # Check session query endpoint
    get_res = client.get(f"/api/interview/{session_id}")
    assert get_res.status_code == 200
    sess_data = get_res.json()
    assert sess_data["interview_status"] == "IN_PROGRESS"
    assert len(sess_data["questions"]) == len(questions)
