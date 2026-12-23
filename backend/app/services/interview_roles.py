"""Resolve public role slugs to historical session foreign keys."""
from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.errors import AppError
from backend.app.db.models import Job, RoleFamily


def resolve_interview_role(db: Session, slug: str) -> tuple[RoleFamily, Job]:
    """Reject old job IDs and unsupported roles on every new session path."""
    family = db.get(RoleFamily, slug)
    if family is None or not family.is_active:
        raise AppError(status_code=404, code="role_not_found", message="Role family not found.")
    if not family.interview_supported:
        raise AppError(
            status_code=400,
            code="role_interview_not_supported",
            message=f"Mock interviews for {family.display_name} are coming soon.",
        )

    key = f"rf_{family.id}"
    job = db.get(Job, key)
    if job is None:
        # Concurrent first sessions may race. Keep the caller's transaction intact.
        try:
            with db.begin_nested():
                job = Job(id=key, title=family.display_name, company="Market Role Family")
                db.add(job)
                db.flush()
        except IntegrityError:
            job = db.get(Job, key)
            if job is None:
                raise
    job.is_legacy = False
    job.required_skills = family.skills_required_json or []
    job.preferred_skills = family.skills_preferred_json or []
    job.question_domains = family.question_domains_json or []
    return family, job
