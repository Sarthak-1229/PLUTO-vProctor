"""API endpoints for resume upload, parsing, and candidate screening."""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.core.errors import AppError
from backend.app.db.database import get_db
from backend.app.db.models import InterviewSession, Job, User
from backend.app.services.authorization import get_user_when_auth_enabled
from backend.app.services.resume_service import resume_service

router = APIRouter(prefix="/api/resume", tags=["Resume"])


@router.post("/upload", response_model=Dict[str, Any])
@router.post("/screen", response_model=Dict[str, Any])
async def upload_or_screen_resume(
    job_id: str = Form(...),
    file: Optional[UploadFile] = File(None),
    resume: Optional[UploadFile] = File(None),
    candidate_name: Optional[str] = Form(None),
    current_user: Optional[User] = Depends(get_user_when_auth_enabled),
    db: Session = Depends(get_db),
):
    """Upload resume (PDF/DOCX), parse sections/skills, and evaluate candidate fit."""
    actual_file = file or resume
    if actual_file is None:
        raise HTTPException(
            status_code=400,
            detail="No resume file uploaded. Please upload a file via 'file' or 'resume' field.",
        )

    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")

    # Validate file type
    raw_name = Path(actual_file.filename or "resume.pdf").name
    filename = raw_name.replace("..", "_") or "resume.pdf"
    fn_lower = filename.lower()
    if not (fn_lower.endswith(".pdf") or fn_lower.endswith(".docx") or fn_lower.endswith(".txt")):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file format. Please upload a PDF or DOCX resume.",
        )

    # Stream upload in fixed chunks with mid-stream size cap, free-disk guard, and magic-byte validation
    from backend.app.services.storage_service import storage_service, stream_upload_to_tempfile

    max_resume_bytes = int(settings.MAX_RESUME_UPLOAD_BYTES)
    storage_service.check_free_disk_for_upload(max_resume_bytes)

    def _validate_resume_magic(head: bytes) -> None:
        if fn_lower.endswith(".pdf") and not head.startswith(b"%PDF"):
            raise HTTPException(status_code=400, detail="Corrupted or invalid PDF file header.")
        if fn_lower.endswith(".docx") and not head.startswith(b"PK\x03\x04"):
            raise HTTPException(status_code=400, detail="Corrupted or invalid DOCX file header.")
        if fn_lower.endswith(".txt") and b"\x00" in head:
            raise HTTPException(status_code=400, detail="Plain text resume contains binary characters.")

    temp_path, _total_bytes = await stream_upload_to_tempfile(
        actual_file,
        max_bytes=max_resume_bytes,
        chunk_bytes=int(settings.UPLOAD_CHUNK_BYTES),
        magic_validator=_validate_resume_magic,
        suffix=Path(filename).suffix.lower() or ".bin",
    )
    try:
        file_bytes = temp_path.read_bytes()
    finally:
        temp_path.unlink(missing_ok=True)

    # Format integrity verification
    if fn_lower.endswith(".pdf"):
        try:
            import io
            import pdfplumber

            with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                if len(pdf.pages) > 15:
                    raise HTTPException(
                        status_code=400,
                        detail="PDF resume exceeds maximum limit of 15 pages.",
                    )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Corrupted or unreadable PDF document.") from exc
    elif fn_lower.endswith(".docx"):
        import io
        import zipfile
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                if "word/document.xml" not in set(zf.namelist()):
                    raise HTTPException(status_code=400, detail="Invalid DOCX archive structure (missing word/document.xml).")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Corrupted or unreadable DOCX archive.") from exc
    elif fn_lower.endswith(".txt"):
        if b"\x00" in file_bytes[:4096]:
            raise HTTPException(status_code=400, detail="Plain text resume contains binary characters.")

    # Parse and validate document actually resembles a resume BEFORE storing or creating a session
    parsed = resume_service.parse_resume(file_bytes, filename)
    if not parsed.get("is_valid_resume", True):
        raise AppError(
            status_code=400,
            code="invalid_resume_document",
            message=parsed.get("invalid_resume_reason") or "Uploaded file does not appear to be a valid resume.",
            details=parsed.get("validation_details"),
        )

    # Save to local storage and replicate to Zoho Stratus if configured
    storage_dir = settings.STORAGE_DIR / "resumes"
    storage_dir.mkdir(parents=True, exist_ok=True)
    session_id = f"sess_{uuid.uuid4().hex[:12]}"
    ext = Path(filename).suffix.lower() or ".pdf"
    stored_filename = f"{session_id}_{uuid.uuid4().hex[:8]}{ext}"
    from backend.app.services.storage_service import storage_service
    storage_service.save_file("resumes", stored_filename, file_bytes)

    # Resolve candidate name (User provided > Authenticated profile > Parsed text > Candidate)
    c_name = (candidate_name or "").strip()
    if (not c_name or c_name.lower() == "candidate") and current_user is not None:
        c_name = current_user.full_name
    if not c_name or c_name.lower() in ("candidate", ""):
        c_name = parsed.get("candidate_name") or "Candidate"

    # Compute fit
    job_dict = {
        "required_skills": job.required_skills or [],
        "preferred_skills": job.preferred_skills or [],
        "min_experience_years": job.min_experience_years,
        "education_levels": job.education_levels or [],
        "pass_threshold": job.pass_threshold,
        "skill_weights": job.skill_weights or {},
    }
    screening = resume_service.calculate_fit(parsed, job_dict)

    # Enforce daily per-user interview cap (P4 abuse protection; 0 = unlimited)
    if current_user is not None and int(getattr(settings, "MAX_INTERVIEWS_PER_USER_PER_DAY", 0)) > 0:
        import datetime
        cutoff = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(hours=24)
        daily_cnt = (
            db.query(InterviewSession)
            .filter(InterviewSession.candidate_user_id == current_user.id, InterviewSession.created_at >= cutoff)
            .count()
        )
        if daily_cnt >= int(settings.MAX_INTERVIEWS_PER_USER_PER_DAY):
            raise AppError(
                status_code=429,
                code="daily_interview_limit_reached",
                message=f"Daily interview limit reached ({settings.MAX_INTERVIEWS_PER_USER_PER_DAY} per 24 hours). Please try again tomorrow.",
            )

    # Create session record in database
    session_obj = InterviewSession(
        id=session_id,
        job_id=job.id,
        candidate_user_id=current_user.id if current_user is not None else None,
        candidate_name=c_name,
        resume_filename=filename,
        resume_text=parsed.get("raw_text", ""),
        parsed_resume={
            "candidate_name": c_name,
            "skills": parsed.get("skills", []),
            "experience_years": parsed.get("experience_years", 0.0),
            "education": parsed.get("education", {}),
            "sections": {k: v[:200] for k, v in parsed.get("sections", {}).items()},
        },
        screening_fit=screening["fit_score"],
        screening_status=screening["status"],
        screening_details=screening,
        interview_status="CREATED",
    )
    db.add(session_obj)
    db.commit()

    from backend.app.services.catalyst_cloud_db import mirror_async
    mirror_async(
        "PlutoSessions",
        {
            "session_id": session_id,
            "candidate_name": c_name,
            "job_id": job.id,
            "screening_fit": str(round(screening["fit_score"] * 100, 1)),
            "screening_status": str(screening["status"]),
        },
        "session_id",
        session_id,
    )

    raw_fit = screening.get("fit_score", 0.0)
    fit_score_val = round(raw_fit * 100, 1) if raw_fit <= 1.0 else round(raw_fit, 1)

    matched_skills = screening.get("matched_required_skills", []) + screening.get("matched_preferred_skills", [])
    if not matched_skills and "matched_skills" in screening:
        matched_skills = screening["matched_skills"]
    missing_skills = screening.get("missing_required_skills", screening.get("missing_skills", []))

    return {
        "session_id": session_id,
        "job_id": job.id,
        "job_title": job.title,
        "company": job.company,
        "candidate_name": c_name,
        "fit_score": fit_score_val,
        "decision": screening.get("decision", screening.get("status", "PASSED")),
        "status": screening.get("status", "PASSED"),
        "skill_score": screening.get("category_scores", {}).get("skills", 0.0),
        "experience_years": parsed.get("experience_years", 0.0),
        "matched_skills": matched_skills,
        "missing_skills": missing_skills,
        "gaps": {
            "missing_skills": missing_skills,
        },
        "parsed_profile": {
            "candidate_name": c_name,
            "skills": parsed.get("skills", []),
            "experience_years": parsed.get("experience_years", 0.0),
            "education": parsed.get("education", {}),
        },
        "parsed_resume": {
            "candidate_name": c_name,
            "skills": parsed.get("skills", []),
            "experience_years": parsed.get("experience_years", 0.0),
            "education": parsed.get("education", {}),
        },
        "zia_insights": parsed.get("zia_insights"),
        "screening": screening,
    }
