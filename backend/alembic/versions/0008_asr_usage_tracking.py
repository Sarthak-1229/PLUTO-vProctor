"""add asr_usage_logs table for Deepgram budget guard and per-session tracking

Revision ID: 0008_asr_usage_tracking
Revises: 0007_processing_jobs_heartbeats
Create Date: 2026-12-21 21:00:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0008_asr_usage_tracking"
down_revision: Union[str, Sequence[str], None] = "0007_processing_jobs_heartbeats"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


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
    if not _has_table("asr_usage_logs"):
        op.create_table(
            "asr_usage_logs",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("session_id", sa.String(length=64), sa.ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("model", sa.String(length=64), nullable=True),
            sa.Column("usage_date_ist", sa.String(length=10), nullable=False),
            sa.Column("audio_seconds", sa.Float(), nullable=False, server_default="0"),
            sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="ok"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    for ix_name, cols in (
        ("ix_asr_usage_logs_provider_date", ["provider", "usage_date_ist"]),
        ("ix_asr_usage_logs_session_id", ["session_id"]),
    ):
        if context.is_offline_mode() or not _has_index("asr_usage_logs", ix_name):
            op.create_index(ix_name, "asr_usage_logs", cols)


def downgrade() -> None:
    if context.is_offline_mode() or _has_table("asr_usage_logs"):
        for ix_name in (
            "ix_asr_usage_logs_session_id",
            "ix_asr_usage_logs_provider_date",
        ):
            if context.is_offline_mode() or _has_index("asr_usage_logs", ix_name):
                op.drop_index(ix_name, table_name="asr_usage_logs")
        op.drop_table("asr_usage_logs")
