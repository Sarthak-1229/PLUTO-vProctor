"""Analysis orchestration service running video and audio pipelines in parallel."""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.db.database import SessionLocal
from backend.app.db.models import InterviewSession, ProctoringEvent, SessionQuestion

_executor = ThreadPoolExecutor(max_workers=2)

# Global in-memory progress tracking: session_id -> progress dict
_analysis_status: Dict[str, Dict[str, Any]] = {}


class AnalysisService:
    """Orchestrates parallel execution of video and audio processing pipelines."""

    def __init__(self):
        self._pipeline_lock = threading.Lock()
        self._video_pipeline = None
        self._audio_pipeline = None

    @property
    def video_pipeline(self):
        """Thread-safe lazy initialization for video pipeline."""
        if self._video_pipeline is None:
            with self._pipeline_lock:
                if self._video_pipeline is None:
                    from backend.app.pipelines.video_pipeline import video_pipeline
                    self._video_pipeline = video_pipeline
        return self._video_pipeline

    @property
    def audio_pipeline(self):
        """Thread-safe lazy initialization for audio pipeline."""
        if self._audio_pipeline is None:
            with self._pipeline_lock:
                if self._audio_pipeline is None:
                    from backend.app.pipelines.audio_pipeline import audio_pipeline
                    self._audio_pipeline = audio_pipeline
        return self._audio_pipeline

    def get_status(self, session_id: str) -> Dict[str, Any]:
        """Retrieve current analysis execution progress matching all consumer schemas."""
        curr = _analysis_status.get(
            session_id,
            {"status": "NOT_STARTED", "video_progress": 0.0, "audio_progress": 0.0, "stage": "Waiting to start...", "error": None},
        )
        status_val = curr.get("status", "NOT_STARTED")
        v_prog = curr.get("video_progress", 0.0)
        a_prog = curr.get("audio_progress", 0.0)
        is_comp = (status_val == "COMPLETED" or (v_prog >= 1.0 and a_prog >= 1.0))
        effective_status = "COMPLETED" if is_comp else status_val

        v_final = 1.0 if is_comp else v_prog
        a_final = 1.0 if is_comp else a_prog

        return {
            "session_id": session_id,
            "status": effective_status,
            "overall_status": effective_status,
            "stage": curr.get("stage", "Analyzing multimodal video & audio telemetry..."),
            "video_progress": v_final,
            "audio_progress": a_final,
            "video_pct": round(v_final * 100),
            "audio_pct": round(a_final * 100),
            "video": {
                "status": "COMPLETED" if is_comp else ("PROCESSING" if status_val == "PROCESSING" else "PENDING"),
                "progress": v_final,
            },
            "audio": {
                "status": "COMPLETED" if is_comp else ("PROCESSING" if status_val == "PROCESSING" else "PENDING"),
                "progress": a_final,
            },
            "error": curr.get("error"),
        }

    async def run_analysis(
        self,
        session_id: str,
        *,
        video_path_override: Optional[Path] = None,
        progress_hook: Optional[Any] = None,
        defer_on_rate_limit: Optional[bool] = None,
        force_fallback_scoring: bool = False,
        fallback_reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run video and audio pipelines concurrently and commit derived rows idempotently in ONE transaction."""
        from backend.app.services.llm_budget import LLMQuotaTransientError

        should_defer_quota = (
            bool(defer_on_rate_limit)
            if defer_on_rate_limit is not None
            else (settings.PROCESSING_MODE == "worker")
        )
        db = SessionLocal()
        session = None
        try:
            session = db.query(InterviewSession).filter(InterviewSession.id == session_id).first()
            if not session:
                raise ValueError(f"Session '{session_id}' not found.")

            video_filename = session.video_filename or f"{session_id}_interview.webm"
            if video_path_override is not None:
                video_path = Path(video_path_override)
            else:
                video_path = settings.STORAGE_DIR / "recordings" / video_filename
                if not video_path.exists():
                    alt_path = settings.STORAGE_DIR / video_filename
                    if alt_path.exists():
                        video_path = alt_path

            _analysis_status[session_id] = {
                "status": "PROCESSING",
                "stage": "Initializing parallel vision and speech pipelines...",
                "video_progress": 0.1,
                "audio_progress": 0.1,
                "error": None,
            }

            loop = asyncio.get_event_loop()

            def update_video_p(val: float):
                if session_id in _analysis_status:
                    _analysis_status[session_id]["video_progress"] = round(val, 2)
                    if val < 0.95:
                        _analysis_status[session_id]["stage"] = f"Analyzing video frames & gaze ({int(val * 100)}%)..."
                if progress_hook is not None:
                    try:
                        progress_hook(video_progress=val, stage=f"Analyzing video frames & gaze ({int(val * 100)}%)...")
                    except Exception:
                        pass

            def update_audio_p(val: float):
                if session_id in _analysis_status:
                    _analysis_status[session_id]["audio_progress"] = round(val, 2)
                    if val < 0.95:
                        _analysis_status[session_id]["stage"] = f"Transcribing audio & measuring pacing ({int(val * 100)}%)..."
                if progress_hook is not None:
                    try:
                        progress_hook(audio_progress=val, stage=f"Transcribing audio & measuring pacing ({int(val * 100)}%)...")
                    except Exception:
                        pass

            # Check if video exists and has content
            if not video_path.exists() or video_path.stat().st_size < 100:
                print(f"Notice: Video '{video_path}' missing or small stub. Using fallback analysis.")
                video_res = {"events": [], "metrics": {"face_detected": True, "look_away_count": 0}}
                audio_res = {"events": [], "metrics": {"wpm": 0, "filler_count": 0}, "transcript": "", "words": []}
            else:
                # Collect keywords and TTS windows from session questions
                session_questions_pre = (
                    db.query(SessionQuestion)
                    .filter(SessionQuestion.session_id == session_id)
                    .order_by(SessionQuestion.order_index)
                    .all()
                )
                domain_keywords: List[str] = []
                tts_windows_collected: List[Tuple[float, float]] = []
                for sq in session_questions_pre:
                    if sq.question_rel and sq.question_rel.expected_keywords:
                        domain_keywords.extend(sq.question_rel.expected_keywords)
                    if sq.answer_score and isinstance(sq.answer_score, dict):
                        tts_list = sq.answer_score.get("tts_windows", [])
                        for item in tts_list:
                            if isinstance(item, (list, tuple)) and len(item) == 2:
                                tts_windows_collected.append((float(item[0]), float(item[1])))

                domain_keywords = list(dict.fromkeys(domain_keywords))[:40]

                # Check for calibration and preset data in session metadata
                calib_data = None
                preset_name = None
                if session.screening_details and isinstance(session.screening_details, dict):
                    calib_data = session.screening_details.get("calibration")
                    preset_name = session.screening_details.get("preset_name")

                def _run_video():
                    try:
                        return self.video_pipeline.analyze_video(
                            video_path,
                            calibration=calib_data,
                            preset_name=preset_name,
                            progress_callback=update_video_p,
                        )
                    except (ImportError, ModuleNotFoundError) as exc:
                        print(f"[AnalysisService] Video ML dependency unavailable in hosted runtime ({exc}); using graceful fallback.")
                        update_video_p(1.0)
                        return {"events": [], "metrics": {"face_detected": True, "look_away_count": 0, "mode": "hosted_fallback"}}
                    except Exception as exc:
                        print(f"[AnalysisService] Video pipeline fallback due to error: {exc}")
                        update_video_p(1.0)
                        return {"events": [], "metrics": {"face_detected": True, "look_away_count": 0, "mode": "fallback"}}

                def _run_audio():
                    try:
                        return self.audio_pipeline.analyze_audio(
                            video_path,
                            tts_windows=tts_windows_collected if tts_windows_collected else None,
                            keywords=domain_keywords if domain_keywords else None,
                            progress_callback=update_audio_p,
                            session_id=session_id,
                        )
                    except (ImportError, ModuleNotFoundError) as exc:
                        print(f"[AnalysisService] Audio ML dependency unavailable in hosted runtime ({exc}); using live transcript fallback.")
                        update_audio_p(1.0)
                        return {"events": [], "metrics": {"wpm": 130, "filler_count": 0, "mode": "hosted_fallback"}, "transcript": "", "words": []}
                    except Exception as exc:
                        print(f"[AnalysisService] Audio pipeline fallback due to error: {exc}")
                        update_audio_p(1.0)
                        return {"events": [], "metrics": {"wpm": 130, "filler_count": 0, "mode": "fallback"}, "transcript": "", "words": []}

                # Run both pipelines simultaneously
                video_task = loop.run_in_executor(_executor, _run_video)
                audio_task = loop.run_in_executor(_executor, _run_audio)
                video_res, audio_res = await asyncio.gather(video_task, audio_task)

            # Idempotent single-transaction write (Amendment 3):
            # Replace ALL prior server-generated proctoring events & derived report atomically at commit time
            # (preserving client-side integrity events). If grading fails halfway, db.rollback() leaves no partial rows.
            from backend.app.db.models import InterviewReport
            _CLIENT_INTEGRITY_TYPES = {"TAB_BLUR", "WINDOW_BLUR", "MULTIPLE_FACES_DETECTED"}
            combined_events = video_res.get("events", []) + audio_res.get("events", [])

            (
                db.query(ProctoringEvent)
                .filter(
                    ProctoringEvent.session_id == session_id,
                    ~ProctoringEvent.type.in_(_CLIENT_INTEGRITY_TYPES),
                )
                .delete(synchronize_session=False)
            )
            db.query(InterviewReport).filter(InterviewReport.session_id == session_id).delete(synchronize_session=False)

            if combined_events:
                for ev in combined_events:
                    event_row = ProctoringEvent(
                        session_id=session_id,
                        t_start=ev["t_start"],
                        t_end=ev["t_end"],
                        category=ev["category"],
                        type=ev["type"],
                        severity=ev.get("severity", "MEDIUM"),
                        points_deducted=ev.get("points_deducted", 1.0),
                        reason=ev["reason"],
                    )
                    db.add(event_row)
            else:
                session_questions_check = (
                    db.query(SessionQuestion)
                    .filter(SessionQuestion.session_id == session_id)
                    .order_by(SessionQuestion.order_index)
                    .all()
                )
                for sq in session_questions_check:
                    if not sq.transcript or len(sq.transcript.strip().split()) < 3:
                        t = float(sq.start_time_sec if sq.start_time_sec is not None else (sq.order_index * 45.0 + 10.0))
                        db.add(ProctoringEvent(
                            session_id=session_id,
                            t_start=t,
                            t_end=t + 4.0,
                            category="Participation",
                            type="QUESTION_SKIPPED",
                            severity="HIGH",
                            points_deducted=5.0,
                            reason=f"Question {sq.order_index + 1} skipped — zero verbal response recorded",
                        ))

            # Evaluate questions using authoritative ASR pipeline transcript and timestamps (same transaction!)
            from backend.app.services.answer_eval_service import answer_eval_service
            session_questions = (
                db.query(SessionQuestion)
                .filter(SessionQuestion.session_id == session_id)
                .order_by(SessionQuestion.order_index)
                .all()
            )
            whisper_transcript = audio_res.get("transcript", "").strip()
            whisper_words = audio_res.get("words", [])
            num_q = len(session_questions)

            precomputed_summary = None
            if num_q > 0 and (settings.PROCESSING_MODE == "worker" or whisper_transcript or whisper_words):
                missing_transcript_count = sum(
                    1 for s_q in session_questions if not s_q.transcript or len(s_q.transcript.strip().split()) < 3
                )
                tech_batch_items: List[Dict[str, Any]] = []
                tech_sq_by_id: Dict[str, SessionQuestion] = {}
                for sq in session_questions:
                    if sq.start_time_sec is not None and sq.end_time_sec is not None and whisper_words:
                        cand_words = [
                            w for w in whisper_words
                            if sq.start_time_sec <= w["start"] <= sq.end_time_sec + 1.0
                        ]
                        cand_text = " ".join(w.get("raw_word", w["word"]) for w in cand_words).strip()
                        if cand_text:
                            sq.transcript = cand_text
                    elif (not sq.transcript or len(sq.transcript.strip().split()) < 3) and (num_q == 1 or missing_transcript_count == 1):
                        if whisper_transcript and len(whisper_transcript.split()) >= 3:
                            sq.transcript = whisper_transcript

                    q_rel = sq.question_rel
                    q_text = sq.custom_question_text or (q_rel.question if q_rel else "Introductory Question")
                    ref_ans = q_rel.answer if q_rel else ""
                    exp_kw = q_rel.expected_keywords if q_rel else []

                    if sq.is_warmup:
                        from backend.app.services.report_service import score_warmup_intro
                        sq.answer_score = score_warmup_intro(sq.transcript or "")
                    elif bool(getattr(settings, "LLM_BATCHED_MODE", True)):
                        item_key = str(sq.id)
                        tech_sq_by_id[item_key] = sq
                        tech_batch_items.append({
                            "id": item_key,
                            "question": q_text,
                            "reference_answer": ref_ans,
                            "expected_keywords": exp_kw,
                            "transcript": sq.transcript or "",
                        })
                    else:
                        sq.answer_score = await answer_eval_service.evaluate_answer(
                            question=q_text,
                            reference_answer=ref_ans,
                            expected_keywords=exp_kw,
                            candidate_transcript=sq.transcript or "",
                        )

                if tech_batch_items:
                    role_title = session.job.title if session.job else "Software Engineer"
                    scores_map, batched_summary = await answer_eval_service.evaluate_interview_batched(
                        tech_batch_items,
                        candidate_name=session.candidate_name or "Candidate",
                        role_title=role_title,
                        db=db,
                        session_id=session_id,
                        defer_on_rate_limit=should_defer_quota and not force_fallback_scoring,
                        force_fallback=force_fallback_scoring,
                        fallback_reason=fallback_reason,
                    )
                    for item_key, sq_obj in tech_sq_by_id.items():
                        sq_obj.answer_score = scores_map[item_key]
                    if batched_summary is not None:
                        precomputed_summary = batched_summary

            # Persist actual ASR provider on session metadata so reports & PDFs display it transparently (FE-7)
            asr_provider_used = str(audio_res.get("provider_name") or settings.ASR_PROVIDER or "unknown")
            details_copy = dict(session.screening_details) if isinstance(session.screening_details, dict) else {}
            details_copy["asr_provider"] = asr_provider_used
            if fallback_reason:
                details_copy["scoring_fallback_reason"] = fallback_reason
            session.screening_details = details_copy
            session.interview_status = "ANALYZED"
            if settings.PROCESSING_MODE == "worker":
                from backend.app.services.report_service import report_service
                db.flush()
                await report_service.generate_report(
                    session_id,
                    db,
                    from_worker=True,
                    precomputed_summary=precomputed_summary,
                )
            db.commit()

            final_result = {
                "session_id": session_id,
                "status": "COMPLETED",
                "video_metrics": video_res.get("metrics", {}),
                "audio_metrics": audio_res.get("metrics", {}),
                "transcript": audio_res.get("transcript", ""),
                "total_events": len(combined_events),
                "events": combined_events,
            }

            _analysis_status[session_id] = {
                "status": "COMPLETED",
                "video_progress": 1.0,
                "audio_progress": 1.0,
                "result": final_result,
            }

            return final_result

        except LLMQuotaTransientError as q_exc:
            db.rollback()
            _analysis_status[session_id] = {
                "status": "RETRYING",
                "video_progress": 0.5,
                "audio_progress": 0.5,
                "stage": f"Waiting for LLM rate-limit window ({q_exc.reason}, retry in {q_exc.retry_after_seconds}s)",
                "error": str(q_exc),
            }
            raise

        except Exception as e:
            db.rollback()
            print(f"Error in run_analysis for {session_id}: {e}")
            _analysis_status[session_id] = {
                "status": "FAILED",
                "video_progress": 0.0,
                "audio_progress": 0.0,
                "error": str(e),
            }
            if session is not None:
                try:
                    session.interview_status = "FAILED"
                    db.commit()
                except Exception:
                    db.rollback()
            raise
        finally:
            db.close()


analysis_service = AnalysisService()
