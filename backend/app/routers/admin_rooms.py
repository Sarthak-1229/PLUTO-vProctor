"""API endpoints for admin interview room creation, question controls, and live orchestration."""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.app.core.errors import AppError
from backend.app.db.database import SessionLocal, get_db
from backend.app.db.models import InterviewRoom, User
from backend.app.services.authorization import require_roles
from backend.app.services.realtime.connection_manager import room_manager
from backend.app.services.room_service import (
    advance_room_question,
    create_room,
    end_interview_room,
    generate_invite_token,
    generate_room_code,
    get_room_for_user,
    list_admin_rooms,
    pause_interview_room,
    reorder_room_questions,
    resume_interview_room,
    serialize_room_snapshot,
    serialize_room_summary,
    skip_room_question,
    start_interview_room,
    transition_room_state,
    _hash_credential,
)
from backend.app.services.security_service import record_audit_event

router = APIRouter(prefix="/api/admin/rooms", tags=["Admin Rooms"])


async def _broadcast_snapshot_async(room_id: str, snapshot: Dict[str, Any]) -> None:
    """Broadcast updated room snapshot to connected WebSocket participants."""
    try:
        await room_manager.broadcast_to_room(
            room_id,
            {"type": "room.snapshot", "snapshot": snapshot},
        )
    except Exception:
        pass


class CreateRoomSchema(BaseModel):
    title: str = Field(..., min_length=3, max_length=255)
    scheduled_at: Optional[datetime] = None
    duration_seconds: Optional[int] = 3600
    proctoring_preset: Optional[str] = "strict"
    assigned_candidate_id: Optional[str] = None
    assigned_candidate_email: Optional[str] = None
    question_set_id: Optional[str] = None
    custom_questions: Optional[List[Dict[str, Any]]] = None
    default_job_id: Optional[str] = None
    timezone: Optional[str] = "UTC"


class ReorderQuestionsSchema(BaseModel):
    ordered_question_ids: List[str] = Field(..., min_length=1)


class RoomActionSchema(BaseModel):
    reason: Optional[str] = None


@router.post("", response_model=Dict[str, Any], status_code=201)
def create_room_endpoint(
    payload: CreateRoomSchema,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
    db: Session = Depends(get_db),
):
    """Create a new interview room with custom or catalog questions."""
    return create_room(
        db,
        admin_user=admin_user,
        title=payload.title,
        scheduled_at=payload.scheduled_at,
        duration_seconds=payload.duration_seconds or 3600,
        proctoring_preset=payload.proctoring_preset or "strict",
        assigned_candidate_id=payload.assigned_candidate_id,
        assigned_candidate_email=payload.assigned_candidate_email,
        question_set_id=payload.question_set_id,
        custom_questions=payload.custom_questions,
        default_job_id=payload.default_job_id,
        timezone=payload.timezone or "UTC",
    )


@router.get("", response_model=List[Dict[str, Any]])
def list_rooms_endpoint(
    status: Optional[str] = None,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
    db: Session = Depends(get_db),
):
    """List interview rooms managed by this administrator."""
    return list_admin_rooms(db, admin_user=admin_user, status_filter=status)


@router.get("/{room_id}", response_model=Dict[str, Any])
def get_room_endpoint(
    room_id: str,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
    db: Session = Depends(get_db),
):
    """Get full details of a specific room including question set and sequence status."""
    room = get_room_for_user(db, room_id, admin_user)
    return serialize_room_summary(room, include_questions=True)


@router.post("/{room_id}/invite", response_model=Dict[str, Any])
def generate_invite_endpoint(
    room_id: str,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
    db: Session = Depends(get_db),
):
    """Regenerate or retrieve fresh invitation tokens and room codes."""
    room = get_room_for_user(db, room_id, admin_user)
    raw_code = generate_room_code()
    raw_token = generate_invite_token()

    room.room_code_hash = _hash_credential(raw_code)
    room.invite_token_hash = _hash_credential(raw_token)

    record_audit_event(
        db,
        action="room.invite_regenerated",
        resource_type="room",
        resource_id=room.id,
        actor_user_id=admin_user.id,
        actor_role=admin_user.role,
    )
    db.commit()

    return {
        "room_id": room.id,
        "room_code": raw_code,
        "invite_token": raw_token,
        "invite_url": f"/rooms/join?token={raw_token}",
    }


async def _run_db_action(fn: Callable[[Session], Any]) -> Any:
    """Execute sync SQLAlchemy room operations on a worker thread with an isolated session (R-1)."""
    def _runner():
        with SessionLocal() as thread_db:
            return fn(thread_db)
    return await run_in_threadpool(_runner)


@router.post("/{room_id}/start", response_model=Dict[str, Any])
async def start_room_endpoint(
    room_id: str,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """Start live interview, activate first question, and broadcast snapshot."""
    snapshot = await _run_db_action(
        lambda tdb: start_interview_room(tdb, room_id, admin_user=tdb.merge(admin_user, load=False))
    )
    await _broadcast_snapshot_async(room_id, snapshot)
    return snapshot


@router.post("/{room_id}/pause", response_model=Dict[str, Any])
async def pause_room_endpoint(
    room_id: str,
    payload: Optional[RoomActionSchema] = None,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """Pause live interview session."""
    reason = payload.reason if payload else None
    snapshot = await _run_db_action(
        lambda tdb: pause_interview_room(
            tdb,
            room_id,
            admin_user=tdb.merge(admin_user, load=False),
            reason=reason,
        )
    )
    await _broadcast_snapshot_async(room_id, snapshot)
    return snapshot


@router.post("/{room_id}/resume", response_model=Dict[str, Any])
async def resume_room_endpoint(
    room_id: str,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """Resume paused live interview."""
    snapshot = await _run_db_action(
        lambda tdb: resume_interview_room(tdb, room_id, admin_user=tdb.merge(admin_user, load=False))
    )
    await _broadcast_snapshot_async(room_id, snapshot)
    return snapshot


@router.post("/{room_id}/advance", response_model=Dict[str, Any])
async def advance_question_endpoint(
    room_id: str,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """Advance to the next question in the room."""
    snapshot = await _run_db_action(
        lambda tdb: advance_room_question(tdb, room_id, admin_user=tdb.merge(admin_user, load=False))
    )
    await _broadcast_snapshot_async(room_id, snapshot)
    return snapshot


@router.post("/{room_id}/skip", response_model=Dict[str, Any])
async def skip_question_endpoint(
    room_id: str,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """Skip currently active question."""
    snapshot = await _run_db_action(
        lambda tdb: skip_room_question(tdb, room_id, admin_user=tdb.merge(admin_user, load=False))
    )
    await _broadcast_snapshot_async(room_id, snapshot)
    return snapshot


@router.post("/{room_id}/reorder", response_model=Dict[str, Any])
async def reorder_questions_endpoint(
    room_id: str,
    payload: ReorderQuestionsSchema,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """Reorder upcoming pending questions (historical/active questions are immutable)."""
    ordered = list(payload.ordered_question_ids)
    snapshot = await _run_db_action(
        lambda tdb: reorder_room_questions(
            tdb,
            room_id,
            admin_user=tdb.merge(admin_user, load=False),
            ordered_question_ids=ordered,
        )
    )
    await _broadcast_snapshot_async(room_id, snapshot)
    return snapshot


@router.post("/{room_id}/end", response_model=Dict[str, Any])
async def end_room_endpoint(
    room_id: str,
    payload: Optional[RoomActionSchema] = None,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """End the live interview room and finalize session."""
    reason = payload.reason if payload else None
    snapshot = await _run_db_action(
        lambda tdb: end_interview_room(
            tdb,
            room_id,
            admin_user=tdb.merge(admin_user, load=False),
            reason=reason,
        )
    )
    await _broadcast_snapshot_async(room_id, snapshot)
    return snapshot


@router.delete("/{room_id}")
async def cancel_room_endpoint(
    room_id: str,
    admin_user: User = Depends(require_roles(["admin", "super_admin"])),
):
    """Cancel and archive an interview room."""
    def _cancel(tdb: Session) -> Dict[str, Any]:
        actor = tdb.merge(admin_user, load=False)
        room = get_room_for_user(tdb, room_id, actor)
        if room.status in ("LIVE", "PROCESSING"):
            raise AppError(status_code=400, code="cannot_cancel_live", message="End the live interview before cancelling the room.")
        transition_room_state(tdb, room, "CANCELLED", actor_user=actor)
        tdb.commit()
        return serialize_room_snapshot(tdb, room, actor)

    snapshot = await _run_db_action(_cancel)
    await _broadcast_snapshot_async(room_id, snapshot)
    return {"status": "cancelled", "room_id": room_id}

