"""Interview session management, question sequencing, and RAG follow-up generation."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.models import InterviewSession, Job, Question, SessionQuestion
from backend.app.services.llm_client import llm_client
from backend.app.services.question_service import question_service


class FollowUpResponse(BaseModel):
    """Schema for LLM generated follow-up question."""
    has_follow_up: bool = Field(description="Whether a follow up is necessary")
    follow_up_question: str = Field(description="Exact text of one supplied dataset question")
    reason: str = Field(default="", description="Reason for follow-up")


class InterviewService:
    """Service orchestrating interview state, question delivery, and adaptive follow-ups."""

    def start_interview(self, session_id: str, db: Session) -> Dict[str, Any]:
        """Start interview session: selects time-bounded questions and populates session_questions table."""
        session = db.query(InterviewSession).filter(InterviewSession.id == session_id).first()
        if not session:
            raise ValueError(f"Session '{session_id}' not found.")

        job = session.job
        job_dict = {
            "required_skills": job.required_skills or [],
            "preferred_skills": job.preferred_skills or [],
            "min_experience_years": job.min_experience_years,
            "education_levels": job.education_levels or [],
            "question_domains": job.question_domains or [],
            "pass_threshold": job.pass_threshold,
            "skill_weights": job.skill_weights or {},
        }

        parsed_resume = session.parsed_resume or {}

        # Run question selection pipeline (Knapsack ~ 12 min envelope)
        selected_questions = question_service.select_questions(
            job_dict=job_dict,
            parsed_resume=parsed_resume,
            target_duration_seconds=720,
        )

        # Remove existing questions if session restarted
        db.query(SessionQuestion).filter(SessionQuestion.session_id == session_id).delete()
        db.commit()

        # Save questions into session_questions
        sq_records = []
        for idx, q in enumerate(selected_questions):
            is_warmup = q.get("is_warmup", False)
            sq = SessionQuestion(
                session_id=session_id,
                question_id=None if is_warmup else q["id"],
                order_index=idx,
                is_warmup=is_warmup,
                is_follow_up=False,
                custom_question_text=q["question"] if is_warmup else None,
            )
            db.add(sq)
            sq_records.append(sq)

        session.interview_status = "IN_PROGRESS"
        db.commit()

        # Build response question list
        out_questions = []
        for idx, q in enumerate(selected_questions):
            out_questions.append({
                "order_index": idx,
                "question_id": q["id"],
                "question": q["question"],
                "type": q.get("type", "explain"),
                "is_warmup": q.get("is_warmup", False),
                "est_seconds": q.get("est_seconds", 70),
                "domain": q.get("domain", "General"),
                "difficulty": q.get("difficulty", 1),
                "expected_keywords": q.get("expected_keywords", []),
            })

        return {
            "session_id": session_id,
            "job_title": job.title,
            "company": job.company,
            "candidate_name": session.candidate_name,
            "total_questions": len(out_questions),
            "questions": out_questions,
        }

    async def generate_rag_followup(
        self,
        session_id: str,
        current_question_id: str,
        transcript: str,
        db: Session,
    ) -> Optional[Dict[str, Any]]:
        """Generate one short adaptive follow-up grounded in 2 nearest dataset Q&A pairs (max 3 per interview)."""
        session = db.query(InterviewSession).filter(InterviewSession.id == session_id).first()
        if not session:
            return None

        # Check existing follow-ups count for this session
        existing_followups = (
            db.query(SessionQuestion)
            .filter(SessionQuestion.session_id == session_id, SessionQuestion.is_follow_up.is_(True))
            .count()
        )
        if existing_followups >= 3:
            return None  # Capped at 3 follow-ups per interview session

        # Retrieve current question details
        curr_q = question_service.questions_by_id.get(current_question_id)
        if not curr_q:
            db_q = db.query(Question).filter(Question.id == current_question_id).first()
            if db_q:
                if db_q.split not in {"train", "val"} or not db_q.spoken_ok:
                    return None
                curr_q = {
                    "id": db_q.id,
                    "question": db_q.question,
                    "answer": db_q.answer,
                    "domain": db_q.domain,
                    "expected_keywords": db_q.expected_keywords or [],
                }
            else:
                sq = (
                    db.query(SessionQuestion)
                    .filter(SessionQuestion.session_id == session_id, SessionQuestion.question_id == current_question_id)
                    .first()
                )
                if sq and sq.custom_question_text:
                    curr_q = {
                        "id": current_question_id,
                        "question": sq.custom_question_text,
                        "answer": "",
                        "domain": "General",
                        "expected_keywords": [],
                    }
        if not curr_q:
            return None

        # If transcript is very detailed (> 120 words), candidate gave a full answer; no follow-up needed
        word_count = len(transcript.split())
        if word_count > 120 or word_count < 3:
            return None

        # Resolve retrieved IDs against the catalog, preserving rank and excluding prior prompts.
        used = {qid for qid, in db.query(SessionQuestion.question_id).filter_by(session_id=session_id)}
        used.add(current_question_id)
        neighbors = await asyncio.to_thread(
            question_service.find_nearest_neighbors, curr_q["question"] + " " + transcript, k=len(used) + 4,
            question_id=current_question_id,
        )
        ids = [row["id"] for row in neighbors if row["id"] not in used]
        if not ids:
            return None
        eligible = {q.id: q for q in db.query(Question).filter(
            Question.id.in_(ids), Question.split.in_(("train", "val")), Question.spoken_ok.is_(True),
        )}
        choices = [eligible[qid] for qid in ids if qid in eligible][:2]
        if not choices:
            return None
        grounding_context = json.dumps([q.question for q in choices], ensure_ascii=False)

        # Check missed keywords from current question (supporting multi-word phrases like "data cleaning")
        exp_kw = curr_q.get("expected_keywords") or []
        cand_lower = transcript.lower()
        cand_tokens = set(w.strip(".,!?:;\"'()").lower() for w in transcript.split())
        missed = [
            kw for kw in exp_kw
            if (
                kw.lower().strip() not in cand_lower
                if " " in kw.strip()
                else kw.lower().strip() not in cand_tokens
            )
        ]
        gap_context = (
            f"Candidate missed these core concepts: {', '.join(missed[:3])}."
            if missed
            else "Candidate answered concisely. Probe practical implementation trade-offs or edge cases."
        )

        system_prompt = (
            "You are an expert technical interviewer. The candidate gave a brief answer. "
            "Choose one question from the supplied list that addresses a gap. Copy its text exactly. "
            "If no question fits, set has_follow_up to false."
        )

        user_prompt = (
            f"Original Question: {curr_q['question']}\n"
            f"Candidate Answer: {transcript}\n\n"
            f"Identified Skill Gaps:\n{gap_context}\n\n"
            f"Domain Reference Knowledge:\n{grounding_context}\n\n"
            'Respond in JSON: {"has_follow_up": true/false, "follow_up_question": "...", "reason": "..."}'
        )

        def fallback():
            if missed:
                probe_concept = missed[0]
                return FollowUpResponse(
                    has_follow_up=True,
                    follow_up_question=choices[0].question,
                    reason=f"Probing core concept '{probe_concept}' missing from answer.",
                )
            return FollowUpResponse(
                has_follow_up=False,
                follow_up_question="",
                reason="Fallback: No follow-up needed.",
            )

        # Option B: deterministic unused spoken dataset question by default (0 live LLM calls, zero stall).
        if not bool(getattr(settings, "LLM_LIVE_FOLLOWUP_ENABLED", False)):
            result = fallback()
        else:
            timeout_sec = float(getattr(settings, "FOLLOWUP_LLM_TIMEOUT_SEC", 3.0) or 3.0)
            try:
                result = await asyncio.wait_for(
                    llm_client.generate_json(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        response_model=FollowUpResponse,
                        fallback_factory=fallback,
                        db=db,
                        session_id=session_id,
                    ),
                    timeout=timeout_sec,
                )
            except asyncio.TimeoutError:
                from backend.app.services.health_telemetry import health_telemetry
                health_telemetry.record_llm_call(used_fallback=True)
                result = fallback()

        if result and result.has_follow_up:
            chosen = next((q for q in choices if q.question == result.follow_up_question.strip()), None)
            if chosen is None:
                from backend.app.services.health_telemetry import health_telemetry
                health_telemetry.record_llm_call(used_fallback=True)
                result = fallback()
                if not result.has_follow_up:
                    return None
                chosen = choices[0]
            # Add follow-up question to database session
            max_order = (
                db.query(SessionQuestion.order_index)
                .filter(SessionQuestion.session_id == session_id)
                .order_by(SessionQuestion.order_index.desc())
                .first()
            )
            next_idx = (max_order[0] + 1) if max_order else 100

            sq_followup = SessionQuestion(
                session_id=session_id,
                question_id=chosen.id,
                order_index=next_idx,
                is_warmup=False,
                is_follow_up=True,
                custom_question_text=chosen.question,
            )
            db.add(sq_followup)
            db.commit()

            return {
                "is_follow_up": True,
                "follow_up_question": chosen.question,
                "order_index": next_idx,
                "reason": result.reason,
            }

        return None


interview_service = InterviewService()
