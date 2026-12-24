"""Report generation service creating structured evaluations, LLM summaries, and exportable PDFs.

Implements Section 5.8 of docs/spec/5c-scoring-report.md.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.models import InterviewReport, InterviewSession, ProctoringEvent, SessionQuestion
from backend.app.services.llm_client import llm_client
from backend.app.services.scoring_engine import scoring_engine


class ReportSummarySchema(BaseModel):
    executive_summary: str = Field(description="2-3 sentence overall candidate assessment")
    strengths: List[str] = Field(description="3 key candidate strengths")
    weaknesses: List[str] = Field(description="3 primary areas needing improvement")
    concrete_tips: List[str] = Field(description="5 actionable recommendations for real interviews")


_INTRO_MARKERS = {
    "name", "experience", "background", "graduated", "degree",
    "university", "college", "worked", "working", "project", "projects", "built",
    "skills", "developer", "engineer", "analyst", "student", "years", "intern",
    "team", "python", "sql", "java", "react", "cloud", "data", "security",
    "passionate", "interested", "role", "currently", "previously",
}


def score_warmup_intro(transcript: str) -> Dict[str, Any]:
    """Deterministically score a warmup self-introduction without rewarding repetitive spam."""
    raw = (transcript or "").strip()
    tokens = re.findall(r"[a-zA-Z0-9']+", raw.lower())
    word_count = len(tokens)
    if word_count == 0:
        return {
            "overall_answer_score": 0.0,
            "algorithmic_score": 0.0,
            "llm_score": 0.0,
            "feedback": "No self-introduction provided (skipped).",
            "reference_answer": "Candidate professional background, skills, and relevant experience.",
            "matched_keywords": [],
            "missed_keywords": ["introduction", "background", "skills"],
            "embedding_similarity": 0.0,
            "rubric_breakdown": {
                "technical_accuracy": 0.0,
                "technical_depth": 0.0,
                "communication_clarity": 0.0,
                "keyword_recall": 0.0,
            },
        }

    unique_tokens = set(tokens)
    unique_ratio = len(unique_tokens) / float(max(word_count, 1))
    marker_hits = sorted(t for t in (unique_tokens & _INTRO_MARKERS) if len(t) >= 3)

    if word_count < 4 or unique_ratio < 0.45:
        score = min(20.0, round(word_count * unique_ratio * 3.0, 1))
        feedback = "Warmup response was too brief or repetitive to evaluate as a self-introduction."
        matched_kw = marker_hits[:3]
        missed_kw = ["background", "skills", "experience"]
    else:
        length_pts = min(40.0, word_count * 1.6)
        diversity_pts = min(30.0, unique_ratio * 35.0)
        marker_pts = min(25.0, len(marker_hits) * 6.0)
        score = round(max(25.0, min(95.0, length_pts + diversity_pts + marker_pts)), 1)
        feedback = (
            "Strong, structured self-introduction."
            if score >= 75.0
            else "Brief self-introduction recorded; consider expanding on projects, skills, and measurable impact."
        )
        matched_kw = marker_hits[:5] if marker_hits else ["intro"]
        missed_kw = [k for k in ("experience", "projects", "skills") if k not in unique_tokens][:2]

    return {
        "overall_answer_score": score,
        "algorithmic_score": score,
        "llm_score": score,
        "feedback": feedback,
        "reference_answer": "Candidate professional background, core skills, and relevant experience.",
        "matched_keywords": matched_kw,
        "missed_keywords": missed_kw,
        "embedding_similarity": round(score / 100.0, 2),
        "rubric_breakdown": {
            "technical_accuracy": score,
            "technical_depth": score,
            "communication_clarity": score,
            "keyword_recall": round(len(matched_kw) / max(len(matched_kw) + len(missed_kw), 1), 2),
        },
    }


def _mastery_label(score: Optional[float]) -> str:
    if score is None:
        return "Not Assessed"
    if score >= 80.0:
        return "Strong"
    if score >= 65.0:
        return "Proficient"
    if score >= 45.0:
        return "Developing"
    return "Gap"


def build_domain_and_skill_breakdowns(
    q_breakdown: List[Dict[str, Any]],
    job: Optional[Any],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Aggregate candidate technical knowledge across every domain and skill/factor in the interview."""
    domain_buckets: Dict[str, Dict[str, Any]] = {}
    skill_buckets: Dict[str, Dict[str, Any]] = {}

    def _ensure_domain(name: str) -> Dict[str, Any]:
        key = name.strip() or "General"
        if key not in domain_buckets:
            domain_buckets[key] = {
                "domain": key,
                "scores": [],
                "answered_count": 0,
                "matched_keywords": [],
                "missed_keywords": [],
                "question_indices": [],
                "skills": [],
            }
        return domain_buckets[key]

    def _ensure_skill(name: str, source: str) -> Dict[str, Any]:
        clean = name.strip()
        key = clean.lower()
        if key not in skill_buckets:
            skill_buckets[key] = {
                "skill": clean,
                "source": source,
                "scores": [],
                "matched_count": 0,
                "missed_count": 0,
                "domains": set(),
            }
        elif source == "Role Required":
            skill_buckets[key]["source"] = "Role Required"
        return skill_buckets[key]

    # Seed role domains & required/preferred skills so unassessed gaps stay visible
    job_domains = list(getattr(job, "question_domains", None) or []) if job else []
    job_required = list(getattr(job, "required_skills", None) or []) if job else []
    job_preferred = list(getattr(job, "preferred_skills", None) or []) if job else []

    for d in job_domains:
        if str(d).strip():
            _ensure_domain(str(d))
    for s in job_required:
        if str(s).strip():
            _ensure_skill(str(s), "Role Required")
    for s in job_preferred:
        if str(s).strip():
            _ensure_skill(str(s), "Role Preferred")

    # Populate from technical (non-warmup) questions
    for q in q_breakdown:
        if q.get("is_warmup"):
            continue
        domain_name = str(q.get("domain") or "General").strip() or "General"
        q_score = float(q.get("score", 0.0))
        matched_kw = list(q.get("matched_keywords") or [])
        missed_kw = list(q.get("missed_keywords") or [])
        q_skills = [str(s).strip() for s in (q.get("skills") or []) if str(s).strip()]
        transcript_text = str(q.get("transcript") or "").strip()
        was_answered = len(transcript_text.split()) >= 3 and "no candidate voice" not in transcript_text.lower()

        dbkt = _ensure_domain(domain_name)
        dbkt["scores"].append(q_score)
        if was_answered:
            dbkt["answered_count"] += 1
        dbkt["question_indices"].append(q.get("order_index", 0) + 1)
        for kw in matched_kw:
            if kw not in dbkt["matched_keywords"]:
                dbkt["matched_keywords"].append(kw)
        for kw in missed_kw:
            if kw not in dbkt["missed_keywords"] and kw not in dbkt["matched_keywords"]:
                dbkt["missed_keywords"].append(kw)
        for sk in q_skills:
            if sk not in dbkt["skills"]:
                dbkt["skills"].append(sk)
            sbkt = _ensure_skill(sk, "Interview Topic")
            sbkt["scores"].append(q_score)
            sbkt["domains"].add(domain_name)
            sbkt["matched_count"] += len(matched_kw)
            sbkt["missed_count"] += len(missed_kw)

        # Track individual technical concepts/factors (e.g., SQL, data cleaning, joins, normalization)
        for kw in matched_kw:
            kw_clean = str(kw).strip()
            if len(kw_clean) >= 2:
                sbkt = _ensure_skill(kw_clean, "Core Concept")
                sbkt["scores"].append(max(q_score, 75.0))
                sbkt["matched_count"] += 1
                sbkt["domains"].add(domain_name)
        for kw in missed_kw:
            kw_clean = str(kw).strip()
            if len(kw_clean) >= 2:
                sbkt = _ensure_skill(kw_clean, "Core Concept")
                sbkt["scores"].append(min(q_score, 35.0))
                sbkt["missed_count"] += 1
                sbkt["domains"].add(domain_name)

        # Link required/preferred role skills when question relates to that skill
        q_blob = (
            f"{q.get('question', '')} {domain_name} {' '.join(q_skills)} "
            f"{' '.join(str(x) for x in matched_kw)} {' '.join(str(x) for x in missed_kw)}"
        ).lower()
        for role_sk in job_required + job_preferred:
            rk = str(role_sk).strip().lower()
            rk_tokens = [tok for tok in re.findall(r"[a-z0-9]+", rk) if len(tok) >= 3]
            if not rk_tokens:
                continue
            if re.search(r"(?<![a-z0-9])" + re.escape(rk) + r"(?![a-z0-9])", q_blob) or any(
                re.search(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", q_blob) for tok in rk_tokens
            ):
                sbkt = skill_buckets.get(rk)
                if sbkt is not None and domain_name not in sbkt["domains"]:
                    sbkt["scores"].append(q_score)
                    sbkt["domains"].add(domain_name)

    domain_breakdown: List[Dict[str, Any]] = []
    for d in domain_buckets.values():
        scores = d["scores"]
        avg_score = round(sum(scores) / len(scores), 1) if scores else None
        domain_breakdown.append({
            "domain": d["domain"],
            "score": avg_score,
            "questions_count": len(scores),
            "answered_count": d["answered_count"],
            "mastery_level": _mastery_label(avg_score),
            "matched_keywords": d["matched_keywords"][:12],
            "missed_keywords": d["missed_keywords"][:12],
            "question_indices": d["question_indices"],
            "skills": d["skills"][:8],
        })
    domain_breakdown.sort(key=lambda x: (x["score"] is None, -(x["score"] or 0.0), x["domain"]))

    skill_breakdown: List[Dict[str, Any]] = []
    source_rank = {"Role Required": 0, "Role Preferred": 1, "Interview Topic": 2, "Core Concept": 3}
    for s in skill_buckets.values():
        scores = s["scores"]
        avg_score = round(sum(scores) / len(scores), 1) if scores else None
        skill_breakdown.append({
            "skill": s["skill"],
            "score": avg_score,
            "mastery_level": _mastery_label(avg_score),
            "source": s["source"],
            "questions_count": len(scores),
            "matched_count": s["matched_count"],
            "missed_count": s["missed_count"],
            "domains": sorted(s["domains"]),
        })
    skill_breakdown.sort(
        key=lambda x: (
            source_rank.get(x["source"], 4),
            x["score"] is None,
            -(x["score"] or 0.0),
            x["skill"],
        )
    )
    return domain_breakdown, skill_breakdown[:24]


class ReportService:
    """Service generating comprehensive evaluation reports, LLM feedback summaries, and PDFs."""

    async def generate_report(
        self,
        session_id: str,
        db: Session,
        *,
        from_worker: bool = False,
        precomputed_summary: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Aggregate session results, compute final scores, generate LLM summary, and save report record."""
        session = db.query(InterviewSession).filter(InterviewSession.id == session_id).first()
        if not session:
            raise ValueError(f"Session '{session_id}' not found.")

        # Gather proctoring events
        events_rows = (
            db.query(ProctoringEvent)
            .filter(ProctoringEvent.session_id == session_id)
            .all()
        )
        proctoring_events = [
            {
                "id": str(e.id),
                "t_start": e.t_start,
                "t_end": e.t_end,
                "category": e.category,
                "type": e.type,
                "points_deducted": e.points_deducted,
                "reason": e.reason,
            }
            for e in events_rows
        ]

        # Gather answer scores
        session_questions = (
            db.query(SessionQuestion)
            .filter(SessionQuestion.session_id == session_id)
            .order_by(SessionQuestion.order_index)
            .all()
        )
        answer_scores = []
        q_breakdown = []

        for sq in session_questions:
            q_rel = sq.question_rel
            q_text = sq.custom_question_text or (q_rel.question if q_rel else "Introductory Question")
            ref_ans = q_rel.answer if q_rel else ""
            exp_kw = list(q_rel.expected_keywords or []) if q_rel else []
            q_domain = (q_rel.domain if q_rel and q_rel.domain else ("Introduction" if sq.is_warmup else "General"))
            q_skills = list(q_rel.skills or []) if (q_rel and isinstance(q_rel.skills, list)) else []
            q_difficulty = q_rel.difficulty if q_rel else None

            score_data = sq.answer_score or {}
            score_val = score_data.get("overall_answer_score")

            if score_val is None:
                if sq.is_warmup:
                    score_data = score_warmup_intro(sq.transcript or "")
                    score_val = score_data["overall_answer_score"]
                elif sq.transcript and len(sq.transcript.strip().split()) >= 3:
                    from backend.app.services.answer_eval_service import answer_eval_service
                    algo_eval = answer_eval_service.evaluate_answer_algorithmic(
                        question=q_text,
                        reference_answer=ref_ans,
                        expected_keywords=exp_kw,
                        candidate_transcript=sq.transcript,
                    )
                    score_val = algo_eval["algorithmic_score"]
                    score_data = {
                        "overall_answer_score": score_val,
                        "algorithmic_score": score_val,
                        "feedback": f"Algorithmic evaluation: {len(algo_eval['matched_keywords'])} concepts covered.",
                        "matched_keywords": algo_eval["matched_keywords"],
                        "missed_keywords": algo_eval["missed_keywords"],
                    }
                else:
                    score_val = 0.0
                    score_data = {
                        "overall_answer_score": 0.0,
                        "feedback": "No candidate voice or transcript recorded for this question.",
                        "matched_keywords": [],
                        "missed_keywords": exp_kw,
                    }

            answer_scores.append(float(score_val))

            raw_rubric = score_data.get("rubric_breakdown") or {}
            clarity_val = raw_rubric.get("communication_clarity", raw_rubric.get("clarity"))
            if clarity_val is None:
                clarity_val = 80.0 if score_val > 60 else (50.0 if score_val > 30 else 0.0)
            rubric_bd = {
                "technical_accuracy": round(float(raw_rubric.get("technical_accuracy", score_val)), 1),
                "technical_depth": round(float(raw_rubric.get("technical_depth", score_val)), 1),
                "communication_clarity": round(float(clarity_val), 1),
                "keyword_recall": round(
                    float(
                        raw_rubric.get(
                            "keyword_recall",
                            len(score_data.get("matched_keywords", [])) / max(len(exp_kw), 1),
                        )
                    ),
                    2,
                ),
            }

            q_breakdown.append({
                "order_index": sq.order_index,
                "is_warmup": bool(sq.is_warmup),
                "domain": q_domain,
                "skills": q_skills,
                "difficulty": q_difficulty,
                "question": q_text,
                "reference_answer": ref_ans,
                "expected_keywords": exp_kw,
                "transcript": sq.transcript or "No candidate voice or transcript recorded for this question.",
                "score": round(float(score_val), 1),
                "feedback": score_data.get("feedback", "Technical response evaluated."),
                "rubric_breakdown": rubric_bd,
                "matched_keywords": score_data.get("matched_keywords", []),
                "missed_keywords": score_data.get("missed_keywords", exp_kw),
            })

        domain_breakdown, skill_breakdown = build_domain_and_skill_breakdowns(q_breakdown, session.job)

        transcripts = [(sq.transcript or "") for sq in session_questions]
        total_spoken_words = sum(len(t.strip().split()) for t in transcripts)

        # Calculate scores via scoring engine
        score_res = scoring_engine.compute_overall_score(
            screening_fit=session.screening_fit,
            proctoring_events=proctoring_events,
            answer_scores=answer_scores,
            transcripts=transcripts,
        )

        # Generate LLM feedback summary from structured statistics only
        cat_scores = score_res["category_scores"]
        domain_lines = "\n".join(
            f"- {d['domain']}: {d['score']}% ({d['mastery_level']}, {d['questions_count']} Qs)"
            if d["score"] is not None
            else f"- {d['domain']}: Not Assessed"
            for d in domain_breakdown
        )
        system_prompt = (
            "You are a senior technical hiring manager. Based solely on the structured interview scores, domain breakdown, "
            "spoken transcripts, and deductions below, generate an executive summary, 3 strengths, 3 weaknesses, "
            "and 5 concrete actionable tips for the candidate. Never invent false praise if scores are low or answers were skipped."
        )

        user_prompt = (
            f"Candidate: {session.candidate_name}\n"
            f"Target Job: {session.job.title if session.job else 'Software Engineer'}\n"
            f"Overall Score: {score_res['overall_score']}/100 (Grade: {score_res['grade']})\n"
            f"Readiness Status: {score_res['readiness_label']}\n"
            f"Resume Fit: {cat_scores['resume_fit']}%\n"
            f"Eye Contact: {cat_scores['eye_contact']}%\n"
            f"Body Language & Motion: {cat_scores['body_motion']}%\n"
            f"Confidence & Fluency: {cat_scores['confidence_fluency']}%\n"
            f"Answer Quality: {cat_scores['answer_quality']}%\n"
            f"Total Spoken Words Across Answers: {total_spoken_words}\n"
            f"Total Proctoring Deductions: {score_res['total_deductions_count']}\n\n"
            f"Domain Performance Breakdown:\n{domain_lines or '- None'}\n\n"
            + "Question-by-Question Spoken Excerpts:\n"
            + "\n".join(
                f"- Q{i+1} [{q['domain']}]: '{q['question'][:70]}' | Score: {q['score']} | Spoken: '{q['transcript'][:120]}'"
                for i, q in enumerate(q_breakdown[:6])
            )
            + "\n\n"
            'Respond strictly in JSON matching the schema: {"executive_summary": "...", "strengths": [...], "weaknesses": [...], "concrete_tips": [...]}'
        )

        def fallback_summary():
            assessed_domains = [d for d in domain_breakdown if d["score"] is not None]
            strong_domains = [d for d in assessed_domains if (d["score"] or 0.0) >= 70.0]
            weak_domains = sorted([d for d in assessed_domains if (d["score"] or 0.0) < 65.0], key=lambda x: x["score"] or 0.0)

            if total_spoken_words < 15 or cat_scores["technical_depth"] <= 15.0:
                return ReportSummarySchema(
                    executive_summary=(
                        f"Candidate completed the session with an overall score of {score_res['overall_score']}% (Grade {score_res['grade']}). "
                        f"Status: {score_res['readiness_label']}. Minimal to no verbal answers were recorded across interview questions, "
                        "requiring a comprehensive retake with spoken answers to establish domain-level technical readiness."
                    ),
                    strengths=[
                        "Session onboarding and camera framing initialized",
                        f"Proctoring Integrity observed at {cat_scores['proctoring_integrity']}% (Eye Contact: {cat_scores['eye_contact']}%)",
                        f"Resume fit evaluated at {cat_scores['resume_fit']}% against target role",
                    ],
                    weaknesses=[
                        "Technical questions were skipped or passed without audible candidate answers",
                        "Spoken articulation, technical fluency, and domain terminology could not be verified",
                        "Absence of structured engineering explanations or trade-off reasoning",
                    ],
                    concrete_tips=[
                        "Speak answers aloud into the microphone for at least 45 to 90 seconds per question",
                        "Attempt every technical question even when unsure, explaining your diagnostic approach",
                        "Structure your answers using STAR: Situation, Task, Action taken, and measurable Result",
                        "Anchor answers with concrete tools, architecture patterns, and domain keywords",
                        "Review core fundamentals of the target role prior to re-attempting the mock interview",
                    ],
                )

            strengths: List[str] = []
            if strong_domains:
                top_d = strong_domains[0]
                strengths.append(f"Strongest domain performance in {top_d['domain']} ({top_d['score']}%)")
            if cat_scores["proctoring_integrity"] >= 80.0:
                strengths.append(f"Consistent proctoring focus and integrity ({cat_scores['proctoring_integrity']}%, Eye Contact: {cat_scores['eye_contact']}%)")
            if cat_scores["confidence_fluency"] >= 75.0:
                strengths.append(f"Clear verbal fluency and steady pacing ({cat_scores['confidence_fluency']}%)")
            if cat_scores["resume_fit"] >= 65.0:
                strengths.append(f"Solid resume alignment with {session.job.title if session.job else 'target role'} ({cat_scores['resume_fit']}%)")
            if not strengths:
                strengths.append(f"Completed full technical assessment covering {len(assessed_domains) or 1} domain(s)")
            while len(strengths) < 3:
                if len(strengths) == 1:
                    strengths.append(f"Recorded {total_spoken_words} spoken words across interview responses")
                else:
                    strengths.append("Engaged consistently through the structured question sequence")

            weaknesses: List[str] = []
            for wd in weak_domains[:2]:
                kw_hint = f" (missed: {', '.join(wd['missed_keywords'][:3])})" if wd["missed_keywords"] else ""
                weaknesses.append(f"Knowledge gap in {wd['domain']} ({wd['score']}%){kw_hint}")
            if cat_scores["eye_contact"] < 75.0:
                weaknesses.append(f"Eye contact consistency dropped to {cat_scores['eye_contact']}%")
            if cat_scores["confidence_fluency"] < 70.0:
                weaknesses.append(f"Fluency & pacing needs refinement ({cat_scores['confidence_fluency']}%)")
            if cat_scores["body_motion"] < 75.0:
                weaknesses.append(f"Posture stability and excess motion reduced body score ({cat_scores['body_motion']}%)")
            if not weaknesses:
                weaknesses.append("Continue deepening production trade-off examples across advanced edge cases")
            while len(weaknesses) < 3:
                if len(weaknesses) == 1:
                    weaknesses.append("Expand answers with explicit metrics, complexity, or failure-mode discussions")
                else:
                    weaknesses.append("Reinforce domain-specific terminology on lower-scoring questions")

            focus_domain = weak_domains[0]["domain"] if weak_domains else (assessed_domains[-1]["domain"] if assessed_domains else "core fundamentals")
            missed_sample = (
                weak_domains[0]["missed_keywords"][:3]
                if weak_domains and weak_domains[0]["missed_keywords"]
                else []
            )
            tips = [
                f"Prioritize targeted revision in {focus_domain}" + (f", focusing on {', '.join(missed_sample)}" if missed_sample else ""),
                "Pause briefly for 1-2 seconds instead of using verbal filler words during transitions",
                "Anchor technical answers with concrete project examples, trade-offs, and measurable results",
                "Maintain steady eye contact near the webcam lens to keep proctoring integrity high",
                "Structure complex answers using Situation, Task, Action, and Result (STAR)",
            ]
            return ReportSummarySchema(
                executive_summary=(
                    f"Candidate achieved an overall readiness score of {score_res['overall_score']}% (Grade {score_res['grade']}) "
                    f"across {len(assessed_domains)} assessed domain(s). Status: {score_res['readiness_label']}."
                    + (f" Highest proficiency in {strong_domains[0]['domain']} ({strong_domains[0]['score']}%)." if strong_domains else "")
                    + (f" Primary improvement area: {weak_domains[0]['domain']} ({weak_domains[0]['score']}%)." if weak_domains else "")
                ),
                strengths=strengths[:3],
                weaknesses=weaknesses[:3],
                concrete_tips=tips[:5],
            )

        existing_report = db.query(InterviewReport).filter(InterviewReport.session_id == session_id).first()
        read_only = settings.PROCESSING_MODE == "worker" and not from_worker
        summary_obj = None
        if precomputed_summary is not None:
            try:
                summary_obj = ReportSummarySchema.model_validate(
                    precomputed_summary.model_dump() if hasattr(precomputed_summary, "model_dump") else precomputed_summary
                )
            except ValidationError:
                summary_obj = None
        elif read_only:
            # Historical reports may predate structured summaries. Never mutate them on GET.
            saved = existing_report.summary if existing_report else None
            if isinstance(saved, dict):
                try:
                    summary_obj = ReportSummarySchema.model_validate(saved)
                except ValidationError:
                    pass  # Render the deterministic summary for older formats.
        elif bool(getattr(settings, "LLM_BATCHED_MODE", True)):
            # Option B: avoid a 2nd LLM call when batched mode is enabled; use deterministic summary if omitted.
            summary_obj = fallback_summary()
        else:
            summary_obj = await llm_client.generate_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=ReportSummarySchema,
                fallback_factory=fallback_summary,
                db=db,
                session_id=session_id,
            )

        if not summary_obj or (not read_only and (total_spoken_words < 15 or cat_scores["technical_depth"] <= 15.0)):
            summary_obj = fallback_summary()

        summary_dict = summary_obj.model_dump()

        # FE-7: compute transparent scoring_mode & asr_provider across graded questions
        modes_seen = {
            str(sq.answer_score.get("scoring_mode"))
            for sq in session_questions
            if isinstance(sq.answer_score, dict) and sq.answer_score.get("scoring_mode") in ("llm", "fallback")
        }
        if modes_seen == {"llm"}:
            scoring_mode = "llm"
        elif modes_seen == {"fallback"}:
            scoring_mode = "fallback"
        elif modes_seen == {"llm", "fallback"}:
            scoring_mode = "mixed"
        else:
            scoring_mode = "fallback"

        scoring_mode_note = (
            "Evaluated using deterministic algorithmic scoring because the LLM rubric was unavailable or skipped."
            if scoring_mode == "fallback"
            else (
                "Some questions used algorithmic fallback scoring because the LLM was temporarily unavailable."
                if scoring_mode == "mixed"
                else None
            )
        )
        asr_provider = (
            (session.screening_details or {}).get("asr_provider")
            if isinstance(session.screening_details, dict)
            else None
        ) or settings.ASR_PROVIDER or "unknown"

        # Save to SQLite/PostgreSQL reports table
        persisted_summary = {
            **summary_dict,
            "domain_breakdown": domain_breakdown,
            "skill_breakdown": skill_breakdown,
            "scoring_mode": scoring_mode,
            "scoring_mode_note": scoring_mode_note,
            "asr_provider": asr_provider,
        }
        if not read_only and existing_report:
            existing_report.overall_score = score_res["overall_score"]
            existing_report.grade = score_res["grade"]
            existing_report.readiness_label = score_res["readiness_label"]
            existing_report.category_scores = cat_scores
            existing_report.summary = persisted_summary
        elif not read_only:
            rep = InterviewReport(
                session_id=session_id,
                overall_score=score_res["overall_score"],
                grade=score_res["grade"],
                readiness_label=score_res["readiness_label"],
                category_scores=cat_scores,
                summary=persisted_summary,
            )
            db.add(rep)

        if not read_only and not from_worker:
            db.commit()

        normalized_timeline = []
        for item in score_res.get("deductions_timeline", []):
            item_copy = dict(item)
            item_copy["t_start"] = item.get("t", item.get("t_start", 0.0))
            item_copy["t_end"] = item_copy.get("t_end", item_copy["t_start"] + 1.0)
            item_copy["points_deducted"] = item.get("points", item.get("points_deducted", 1.0))
            normalized_timeline.append(item_copy)

        cat_scores_normalized = dict(cat_scores)
        cat_scores_normalized["communication"] = cat_scores.get("confidence_fluency", 0.0)
        cat_scores_normalized["resume_relevance"] = cat_scores.get("resume_fit", 0.0)

        total_pts_deducted = round(sum(float(d.get("points_deducted", 0.0)) for d in normalized_timeline), 1)

        avg_tech_accuracy = round(
            sum(float(q.get("rubric_breakdown", {}).get("technical_accuracy", q["score"])) for q in q_breakdown) / max(len(q_breakdown), 1),
            1,
        ) if q_breakdown else score_res["overall_score"]

        avg_depth = round(
            sum(float(q.get("rubric_breakdown", {}).get("technical_depth", q["score"])) for q in q_breakdown) / max(len(q_breakdown), 1),
            1,
        ) if q_breakdown else score_res["overall_score"]

        radar_metrics = {
            "technical_accuracy": avg_tech_accuracy,
            "problem_solving_depth": avg_depth,
            "communication_clarity": cat_scores.get("confidence_fluency", 0.0),
            "proctoring_integrity": cat_scores.get("proctoring_integrity", 0.0),
            "role_relevance": cat_scores.get("resume_fit", 0.0),
        }

        return {
            "session_id": session_id,
            "candidate_name": session.candidate_name,
            "job_title": session.job.title if session.job else "",
            "company": session.job.company if session.job else "",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "overall_score": score_res["overall_score"],
            "grade": score_res["grade"],
            "readiness_label": score_res["readiness_label"],
            "category_scores": cat_scores_normalized,
            "radar_metrics": radar_metrics,
            "domain_breakdown": domain_breakdown,
            "skill_breakdown": skill_breakdown,
            "summary": summary_dict,
            "scoring_mode": scoring_mode,
            "scoring_mode_note": scoring_mode_note,
            "asr_provider": asr_provider,
            "deductions_timeline": normalized_timeline,
            "deduction_timeline": normalized_timeline,
            "total_deductions": total_pts_deducted,
            "questions_breakdown": q_breakdown,
        }

    def generate_pdf_report(self, report_data: Dict[str, Any]) -> bytes:
        """Generate a multi-page, properly wrapped evaluation dossier PDF using ReportLab Platypus."""
        from xml.sax.saxutils import escape
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import (
            HRFlowable,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )

        def _p(text: Any) -> str:
            return escape(str(text or ""))

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            leftMargin=0.6 * inch,
            rightMargin=0.6 * inch,
            topMargin=0.55 * inch,
            bottomMargin=0.55 * inch,
        )
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "PlutoTitle", parent=styles["Heading1"], fontSize=17, textColor=colors.black, spaceAfter=4
        )
        h2_style = ParagraphStyle(
            "PlutoH2", parent=styles["Heading2"], fontSize=12, textColor=colors.black, spaceBefore=12, spaceAfter=5
        )
        body_style = ParagraphStyle(
            "PlutoBody", parent=styles["BodyText"], fontSize=9.2, leading=13, textColor=colors.HexColor("#1f2937")
        )
        small_style = ParagraphStyle(
            "PlutoSmall", parent=styles["BodyText"], fontSize=8, leading=11, textColor=colors.HexColor("#374151")
        )

        story: List[Any] = []

        # Branded Neo-Brutalist header banner
        header_tbl = Table(
            [[
                Paragraph(
                    "<b>PLUTO vProctor - Official Evaluation Dossier</b><br/>"
                    f"<font size='9'>{_p(report_data.get('candidate_name', 'Candidate'))} | "
                    f"{_p(report_data.get('job_title', ''))} ({_p(report_data.get('company', ''))})</font><br/>"
                    f"<font size='8'>Session: {_p(report_data.get('session_id', ''))} | "
                    f"Date: {datetime.now(timezone.utc).strftime('%B %d, %Y')}</font>",
                    title_style,
                ),
                Paragraph(
                    f"<b><font size='20'>{report_data.get('overall_score', 0)}/100</font></b><br/>"
                    f"<font size='10'>Grade: {_p(report_data.get('grade', 'N/A'))}</font>",
                    ParagraphStyle("ScoreBox", parent=body_style, alignment=1, textColor=colors.black),
                ),
            ]],
            colWidths=[5.4 * inch, 1.9 * inch],
        )
        header_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#FFE600")),
            ("BACKGROUND", (1, 0), (1, 0), colors.white),
            ("BOX", (0, 0), (-1, -1), 1.8, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), 1.2, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        story.append(header_tbl)
        story.append(Spacer(1, 6))
        story.append(Paragraph(f"<b>Readiness Status:</b> {_p(report_data.get('readiness_label', ''))}", body_style))
        rep_sum = report_data.get("summary", {}) or {}
        s_mode = report_data.get("scoring_mode") or rep_sum.get("scoring_mode") or "unknown"
        a_prov = report_data.get("asr_provider") or rep_sum.get("asr_provider") or "unknown"
        story.append(
            Paragraph(
                f"<b>Scoring Mode:</b> {_p(str(s_mode).upper())} &nbsp;|&nbsp; <b>ASR Provider:</b> {_p(a_prov)}",
                small_style,
            )
        )
        s_note = report_data.get("scoring_mode_note") or rep_sum.get("scoring_mode_note")
        if s_note:
            story.append(Paragraph(f"<i>Note: {_p(s_note)}</i>", small_style))

        # Category Breakdown Table
        story.append(Paragraph("Category Performance Breakdown", h2_style))
        cats = report_data.get("category_scores", {})
        cat_rows = [["Category", "Score"]]
        for key in ("technical_depth", "confidence_fluency", "proctoring_integrity", "resume_fit", "eye_contact", "body_motion"):
            if key in cats:
                cat_rows.append([key.replace("_", " ").title(), f"{float(cats[key]):.1f}%"])
        cat_tbl = Table(cat_rows, colWidths=[5.3 * inch, 2.0 * inch], repeatRows=1)
        cat_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.black),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#FFE600")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F0EA")]),
            ("GRID", (0, 0), (-1, -1), 0.75, colors.black),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(cat_tbl)

        # Domain Knowledge Breakdown Table
        domains = report_data.get("domain_breakdown") or []
        if domains:
            story.append(Paragraph("Domain-Wise Technical Knowledge Breakdown", h2_style))
            dom_rows = [["Domain", "Score", "Mastery", "Qs", "Key Concepts (Matched / Missed)"]]
            for d in domains:
                score_txt = f"{float(d['score']):.1f}%" if d.get("score") is not None else "N/A"
                matched = ", ".join(str(x) for x in (d.get("matched_keywords") or [])[:4]) or "None"
                missed = ", ".join(str(x) for x in (d.get("missed_keywords") or [])[:4]) or "None"
                dom_rows.append([
                    Paragraph(_p(d.get("domain", "")), small_style),
                    score_txt,
                    _p(d.get("mastery_level", "")),
                    str(d.get("questions_count", 0)),
                    Paragraph(f"<b>Matched:</b> {_p(matched)}<br/><b>Missed:</b> {_p(missed)}", small_style),
                ])
            dom_tbl = Table(dom_rows, colWidths=[1.55 * inch, 0.7 * inch, 0.9 * inch, 0.45 * inch, 3.7 * inch], repeatRows=1)
            dom_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#111827")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.2),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F0EA")]),
                ("GRID", (0, 0), (-1, -1), 0.75, colors.black),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(dom_tbl)

        # Skill & Factor Mastery Table
        skills = report_data.get("skill_breakdown") or []
        if skills:
            story.append(Paragraph("Skill & Factor Mastery", h2_style))
            sk_rows = [["Skill / Factor", "Source", "Score", "Mastery"]]
            for s in skills[:18]:
                score_txt = f"{float(s['score']):.1f}%" if s.get("score") is not None else "N/A"
                sk_rows.append([
                    _p(s.get("skill", "")),
                    _p(s.get("source", "")),
                    score_txt,
                    _p(s.get("mastery_level", "")),
                ])
            sk_tbl = Table(sk_rows, colWidths=[3.0 * inch, 1.5 * inch, 1.1 * inch, 1.7 * inch], repeatRows=1)
            sk_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#FFE600")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.black),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.2),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                ("GRID", (0, 0), (-1, -1), 0.65, colors.black),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(sk_tbl)

        # Executive Summary, Strengths, Weaknesses, Tips
        summary = report_data.get("summary", {}) or {}
        story.append(Paragraph("Executive Summary", h2_style))
        story.append(Paragraph(_p(summary.get("executive_summary", "")), body_style))

        story.append(Paragraph("Key Strengths", h2_style))
        for st in summary.get("strengths", []):
            story.append(Paragraph(f"+ {_p(st)}", body_style))

        story.append(Paragraph("Areas for Improvement", h2_style))
        for wk in summary.get("weaknesses", []):
            story.append(Paragraph(f"- {_p(wk)}", body_style))

        story.append(Paragraph("Actionable Preparation Tips", h2_style))
        for i, tip in enumerate(summary.get("concrete_tips", [])[:5], 1):
            story.append(Paragraph(f"{i}. {_p(tip)}", body_style))

        # Question-by-Question Summary Table
        qs = report_data.get("questions_breakdown") or []
        if qs:
            story.append(Spacer(1, 6))
            story.append(HRFlowable(width="100%", thickness=1, color=colors.black))
            story.append(Paragraph("Question-by-Question Evaluation", h2_style))
            q_rows = [["#", "Domain", "Question", "Score"]]
            for i, q in enumerate(qs, 1):
                q_rows.append([
                    str(i),
                    Paragraph(_p(q.get("domain", "General")), small_style),
                    Paragraph(_p(q.get("question", "")), small_style),
                    f"{float(q.get('score', 0.0)):.0f}/100",
                ])
            q_tbl = Table(q_rows, colWidths=[0.35 * inch, 1.35 * inch, 4.75 * inch, 0.85 * inch], repeatRows=1)
            q_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.black),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F0EA")]),
                ("GRID", (0, 0), (-1, -1), 0.65, colors.black),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(q_tbl)

        doc.build(story)
        buffer.seek(0)
        return buffer.getvalue()


report_service = ReportService()
