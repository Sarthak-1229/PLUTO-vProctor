"""add P1 composite query indexes for sessions, proctoring_events, and external_job_postings

Revision ID: 0006_add_p1_query_indexes
Revises: 0005_ext_jobs_and_pwd_flag
Create Date: 2026-12-21 19:20:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0006_add_p1_query_indexes"
down_revision: Union[str, Sequence[str], None] = "0005_ext_jobs_and_pwd_flag"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEXES = (
    ("ix_sessions_candidate_user_id_created_at", "sessions", ["candidate_user_id", "created_at"]),
    ("ix_proctoring_events_session_id_t_start", "proctoring_events", ["session_id", "t_start"]),
    ("ix_external_job_postings_active_mapped", "external_job_postings", ["is_active", "mapped_job_id"]),
)


def _insp():
    return None if context.is_offline_mode() else sa.inspect(op.get_bind())


def _has_index(table_name: str, index_name: str) -> bool:
    insp = _insp()
    if insp is None or not insp.has_table(table_name):
        return False
    return any(ix.get("name") == index_name for ix in insp.get_indexes(table_name))


def upgrade() -> None:
    for ix_name, table_name, cols in _INDEXES:
        if context.is_offline_mode() or not _has_index(table_name, ix_name):
            op.create_index(ix_name, table_name, cols)


def downgrade() -> None:
    for ix_name, table_name, _cols in reversed(_INDEXES):
        if context.is_offline_mode() or _has_index(table_name, ix_name):
            op.drop_index(ix_name, table_name=table_name)
