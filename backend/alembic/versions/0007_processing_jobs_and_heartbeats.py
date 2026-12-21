"""add processing_jobs durable queue (partial unique active index) and worker_heartbeats

Revision ID: 0007_processing_jobs_heartbeats
Revises: 0006_add_p1_query_indexes
Create Date: 2026-12-21 19:55:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0007_processing_jobs_heartbeats"
down_revision: Union[str, Sequence[str], None] = "0006_add_p1_query_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE_PREDICATE = "status IN ('QUEUED', 'RUNNING', 'RETRYING')"


def _insp():
    return None if context.is_offline_mode() else sa.inspect(op.get_bind())


def _has_table(table_name: str) -> bool:
    insp = _insp()
    return False if insp is None else insp.has_table(table_name)


def _has_index(table_name: str, index_name: str) -> bool:
    insp = _insp()
    if insp is None or not insp.has_table(table_name):
        return False
    return any(ix.get("name") == index_name for ix in insp.get_indexes(table_name))


def upgrade() -> None:
    if not _has_table("processing_jobs"):
        op.create_table(
            "processing_jobs",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("session_id", sa.String(length=64), sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False, server_default="FULL_ANALYSIS"),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="QUEUED"),
            sa.Column("stage", sa.String(length=255), nullable=False, server_default="Queued"),
            sa.Column("video_progress", sa.Float(), nullable=False, server_default="0"),
            sa.Column("audio_progress", sa.Float(), nullable=False, server_default="0"),
            sa.Column("percent", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("run_after", sa.DateTime(), nullable=False),
            sa.Column("locked_by", sa.String(length=128), nullable=True),
            sa.Column("locked_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("duration_seconds", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )

    for ix_name, cols in (
        ("ix_processing_jobs_session_id", ["session_id"]),
        ("ix_processing_jobs_status", ["status"]),
        ("ix_processing_jobs_run_after", ["run_after"]),
        ("ix_processing_jobs_locked_at", ["locked_at"]),
        ("ix_processing_jobs_claim", ["status", "run_after"]),
        ("ix_processing_jobs_session_status", ["session_id", "status"]),
    ):
        if context.is_offline_mode() or not _has_index("processing_jobs", ix_name):
            op.create_index(ix_name, "processing_jobs", cols)

    if context.is_offline_mode() or not _has_index("processing_jobs", "uq_processing_jobs_one_active_per_session"):
        op.create_index(
            "uq_processing_jobs_one_active_per_session",
            "processing_jobs",
            ["session_id"],
            unique=True,
            postgresql_where=sa.text(_ACTIVE_PREDICATE),
            sqlite_where=sa.text(_ACTIVE_PREDICATE),
        )

    if not _has_table("worker_heartbeats"):
        op.create_table(
            "worker_heartbeats",
            sa.Column("worker_id", sa.String(length=128), nullable=False),
            sa.Column("hostname", sa.String(length=255), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="alive"),
            sa.Column("current_job_id", sa.String(length=64), nullable=True),
            sa.Column("concurrency", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("last_heartbeat_at", sa.DateTime(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("meta_json", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("worker_id"),
        )

    if context.is_offline_mode() or not _has_index("worker_heartbeats", "ix_worker_heartbeats_last_heartbeat_at"):
        op.create_index("ix_worker_heartbeats_last_heartbeat_at", "worker_heartbeats", ["last_heartbeat_at"])


def downgrade() -> None:
    if _has_table("worker_heartbeats"):
        if context.is_offline_mode() or _has_index("worker_heartbeats", "ix_worker_heartbeats_last_heartbeat_at"):
            op.drop_index("ix_worker_heartbeats_last_heartbeat_at", table_name="worker_heartbeats")
        op.drop_table("worker_heartbeats")

    if _has_table("processing_jobs"):
        for ix_name in (
            "uq_processing_jobs_one_active_per_session",
            "ix_processing_jobs_session_status",
            "ix_processing_jobs_claim",
            "ix_processing_jobs_locked_at",
            "ix_processing_jobs_run_after",
            "ix_processing_jobs_status",
            "ix_processing_jobs_session_id",
        ):
            if context.is_offline_mode() or _has_index("processing_jobs", ix_name):
                op.drop_index(ix_name, table_name="processing_jobs")
        op.drop_table("processing_jobs")
