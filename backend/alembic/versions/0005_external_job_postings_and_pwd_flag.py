"""external_job_postings table and users.must_change_password flag

Revision ID: 0005_ext_jobs_and_pwd_flag
Revises: 0004_phase3_rooms_signaling
Create Date: 2026-12-21 19:10:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0005_ext_jobs_and_pwd_flag"
down_revision: Union[str, Sequence[str], None] = "0004_phase3_rooms_signaling"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _insp():
    return None if context.is_offline_mode() else sa.inspect(op.get_bind())


def _has_table(table_name: str) -> bool:
    insp = _insp()
    return False if insp is None else insp.has_table(table_name)


def _has_column(table_name: str, column_name: str) -> bool:
    insp = _insp()
    if insp is None or not insp.has_table(table_name):
        return False
    return any(col.get("name") == column_name for col in insp.get_columns(table_name))


def _has_index(table_name: str, index_name: str) -> bool:
    insp = _insp()
    if insp is None or not insp.has_table(table_name):
        return False
    return any(ix.get("name") == index_name for ix in insp.get_indexes(table_name))


def _create_index_if_missing(index_name: str, table_name: str, columns: list[str], unique: bool = False) -> None:
    if context.is_offline_mode() or not _has_index(table_name, index_name):
        op.create_index(index_name, table_name, columns, unique=unique)


def upgrade() -> None:
    """Create external_job_postings with indexes and add users.must_change_password."""
    if not _has_table("external_job_postings"):
        op.create_table(
            "external_job_postings",
            sa.Column("id", sa.String(length=96), nullable=False),
            sa.Column("source", sa.String(length=40), nullable=False),
            sa.Column("external_id", sa.String(length=128), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=False),
            sa.Column("company", sa.String(length=255), nullable=False, server_default="Unknown"),
            sa.Column("location", sa.String(length=255), nullable=False, server_default="Remote"),
            sa.Column("work_mode", sa.String(length=32), nullable=False, server_default="Remote"),
            sa.Column("category", sa.String(length=128), nullable=True),
            sa.Column("level", sa.String(length=64), nullable=True),
            sa.Column("openings_count", sa.Integer(), nullable=True),
            sa.Column("salary_text", sa.String(length=128), nullable=True),
            sa.Column("skills_json", sa.JSON(), nullable=False),
            sa.Column("apply_url", sa.String(length=1024), nullable=False),
            sa.Column("description_excerpt", sa.Text(), nullable=True),
            sa.Column("mapped_job_id", sa.String(length=64), nullable=True),
            sa.Column("published_at", sa.String(length=64), nullable=True),
            sa.Column("fetched_at", sa.DateTime(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.PrimaryKeyConstraint("id"),
        )

    _create_index_if_missing("ix_external_job_postings_external_id", "external_job_postings", ["external_id"])
    _create_index_if_missing("ix_external_job_postings_fetched_at", "external_job_postings", ["fetched_at"])
    _create_index_if_missing("ix_external_job_postings_is_active", "external_job_postings", ["is_active"])
    _create_index_if_missing("ix_external_job_postings_source", "external_job_postings", ["source"])
    _create_index_if_missing("ix_external_job_postings_title", "external_job_postings", ["title"])

    if not _has_column("users", "must_change_password"):
        with op.batch_alter_table("users") as batch_op:
            batch_op.add_column(
                sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false())
            )


def downgrade() -> None:
    """Revert users.must_change_password and drop external_job_postings with indexes."""
    if _has_column("users", "must_change_password"):
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_column("must_change_password")

    if _has_table("external_job_postings"):
        for ix_name in (
            "ix_external_job_postings_title",
            "ix_external_job_postings_source",
            "ix_external_job_postings_is_active",
            "ix_external_job_postings_fetched_at",
            "ix_external_job_postings_external_id",
        ):
            if context.is_offline_mode() or _has_index("external_job_postings", ix_name):
                op.drop_index(ix_name, table_name="external_job_postings")
        op.drop_table("external_job_postings")
