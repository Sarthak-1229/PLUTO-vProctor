"""add llm_usage_logs and provider_runtime_metrics for org-wide LLM quota and shared counters

Revision ID: 0011_llm_usage_and_metrics
Revises: 0010_one_active_market_ingest
Create Date: 2026-12-24 01:15:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0011_llm_usage_and_metrics"
down_revision: Union[str, Sequence[str], None] = "0010_one_active_market_ingest"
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
    if context.is_offline_mode() or not _has_table("llm_usage_logs"):
        op.create_table(
            "llm_usage_logs",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("session_id", sa.String(length=64), sa.ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("model", sa.String(length=80), nullable=True),
            sa.Column("usage_date_ist", sa.String(length=10), nullable=False),
            sa.Column("request_count", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="ok"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    for ix_name, cols in (
        ("ix_llm_usage_logs_provider_date", ["provider", "usage_date_ist"]),
        ("ix_llm_usage_logs_provider_created", ["provider", "created_at"]),
        ("ix_llm_usage_logs_session_id", ["session_id"]),
    ):
        if context.is_offline_mode() or not _has_index("llm_usage_logs", ix_name):
            op.create_index(ix_name, "llm_usage_logs", cols)

    if context.is_offline_mode() or not _has_table("provider_runtime_metrics"):
        op.create_table(
            "provider_runtime_metrics",
            sa.Column("metric_key", sa.String(length=96), nullable=False),
            sa.Column("value", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("metric_key"),
        )


def downgrade() -> None:
    if context.is_offline_mode() or _has_table("provider_runtime_metrics"):
        op.drop_table("provider_runtime_metrics")

    if context.is_offline_mode() or _has_table("llm_usage_logs"):
        for ix_name in (
            "ix_llm_usage_logs_session_id",
            "ix_llm_usage_logs_provider_created",
            "ix_llm_usage_logs_provider_date",
        ):
            if context.is_offline_mode() or _has_index("llm_usage_logs", ix_name):
                op.drop_index(ix_name, table_name="llm_usage_logs")
        op.drop_table("llm_usage_logs")
