"""add composite market performance indexes on job_postings

Revision ID: 0012_market_perf_indexes
Revises: 0011_llm_usage_and_metrics
Create Date: 2026-12-24 19:25:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0012_market_perf_indexes"
down_revision: Union[str, Sequence[str], None] = "0011_llm_usage_and_metrics"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_index(table_name: str, index_name: str) -> bool:
    if context.is_offline_mode():
        return False
    insp = sa.inspect(op.get_bind())
    if not insp.has_table(table_name):
        return False
    return any(ix.get("name") == index_name for ix in insp.get_indexes(table_name))


def upgrade() -> None:
    if context.is_offline_mode() or not _has_index("job_postings", "ix_job_postings_active_family_seen"):
        op.create_index(
            "ix_job_postings_active_family_seen",
            "job_postings",
            ["is_active", "role_family_id", "last_seen_at"],
        )
    if context.is_offline_mode() or not _has_index("job_postings", "ix_job_postings_active_seen"):
        op.create_index(
            "ix_job_postings_active_seen",
            "job_postings",
            ["is_active", "last_seen_at"],
        )


def downgrade() -> None:
    if context.is_offline_mode() or _has_index("job_postings", "ix_job_postings_active_seen"):
        op.drop_index("ix_job_postings_active_seen", table_name="job_postings")
    if context.is_offline_mode() or _has_index("job_postings", "ix_job_postings_active_family_seen"):
        op.drop_index("ix_job_postings_active_family_seen", table_name="job_postings")
