"""P6 real job-market schema: role_families, job_postings, role_market_stats, ingestion_runs, unmet_role_demand

Revision ID: 0009_real_jobs
Revises: 0008_asr_usage_tracking
Create Date: 2026-12-21 21:20:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0009_real_jobs"
down_revision: Union[str, Sequence[str], None] = "0008_asr_usage_tracking"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_ACTIVE_PREDICATE = "status IN ('QUEUED', 'RUNNING', 'RETRYING')"
_NEW_ACTIVE_PREDICATE = "session_id IS NOT NULL AND status IN ('QUEUED', 'RUNNING', 'RETRYING')"

# A 0008 worker cannot process sessionless work. Keep it outside the old
# queue on rollback and restore by column name (SQLite batch order may vary).
_ARCHIVE = "alembic_0009_sessionless_jobs"
_COLUMNS = (
    "id, session_id, kind, status, stage, video_progress, audio_progress, percent, "
    "attempts, max_attempts, run_after, locked_by, locked_at, last_error, "
    "duration_seconds, created_at, updated_at, completed_at, payload_json"
)


def _archive_sessionless_jobs() -> None:
    """Move incompatible jobs before enforcing the old NOT NULL constraint."""
    if op.get_context().dialect.name == "postgresql":
        op.execute("LOCK TABLE processing_jobs IN ACCESS EXCLUSIVE MODE")
    predicate = "FROM processing_jobs WHERE session_id IS NULL"
    if not context.is_offline_mode():
        if not op.get_bind().scalar(sa.text(f"SELECT count(*) {predicate}")):
            return
    op.execute(f"CREATE TABLE {_ARCHIVE} AS SELECT {_COLUMNS} {predicate}")
    op.execute(f"DELETE {predicate}")


def _restore_sessionless_jobs() -> None:
    """Restore archived work after the queue accepts NULL session IDs again."""
    restore = f"INSERT INTO processing_jobs ({_COLUMNS}) SELECT {_COLUMNS} FROM {_ARCHIVE}"
    if context.is_offline_mode():
        # PostgreSQL scripts must work both on a fresh upgrade and after rollback.
        op.execute(
            f"DO $$ BEGIN IF to_regclass('{_ARCHIVE}') IS NOT NULL THEN "
            f"{restore}; DROP TABLE {_ARCHIVE}; END IF; END $$"
        )
    elif _has_table(_ARCHIVE):
        op.execute(restore)
        op.drop_table(_ARCHIVE)


def _insp():
    return None if context.is_offline_mode() else sa.inspect(op.get_bind())


def _has_table(table_name: str) -> bool:
    insp = _insp()
    return False if insp is None else insp.has_table(table_name)


def _has_column(table_name: str, col_name: str) -> bool:
    insp = _insp()
    if insp is None or not insp.has_table(table_name):
        return False
    return any(c.get("name") == col_name for c in insp.get_columns(table_name))


def _has_index(table_name: str, index_name: str) -> bool:
    insp = _insp()
    if insp is None or not insp.has_table(table_name):
        return False
    return any(ix.get("name") == index_name for ix in insp.get_indexes(table_name))


def upgrade() -> None:
    # 1. role_families
    if not _has_table("role_families"):
        op.create_table(
            "role_families",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("display_name", sa.String(length=128), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("aliases_json", sa.JSON(), nullable=False),
            sa.Column("skills_required_json", sa.JSON(), nullable=False),
            sa.Column("skills_preferred_json", sa.JSON(), nullable=False),
            sa.Column("question_domains_json", sa.JSON(), nullable=False),
            sa.Column("seniority_levels_json", sa.JSON(), nullable=False),
            sa.Column("coverage_questions", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("interview_supported", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.PrimaryKeyConstraint("id"),
        )
    if context.is_offline_mode() or not _has_index("role_families", "ix_role_families_is_active"):
        op.create_index("ix_role_families_is_active", "role_families", ["is_active"])

    # 2. job_postings
    if not _has_table("job_postings"):
        op.create_table(
            "job_postings",
            sa.Column("id", sa.String(length=96), nullable=False),
            sa.Column("source", sa.String(length=40), nullable=False),
            sa.Column("external_id", sa.String(length=128), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=False),
            sa.Column("normalized_title", sa.String(length=255), nullable=False),
            sa.Column("company", sa.String(length=255), nullable=False, server_default="Unknown"),
            sa.Column("location_city", sa.String(length=128), nullable=True),
            sa.Column("location_state", sa.String(length=128), nullable=True),
            sa.Column("country", sa.String(length=16), nullable=False, server_default="IN"),
            sa.Column("work_mode", sa.String(length=32), nullable=False, server_default="Onsite"),
            sa.Column("level", sa.String(length=32), nullable=True),
            sa.Column("role_family_id", sa.String(length=64), sa.ForeignKey("role_families.id", ondelete="SET NULL"), nullable=True),
            sa.Column("mapping_score", sa.Float(), nullable=False, server_default="0"),
            sa.Column("mapping_method", sa.String(length=64), nullable=True),
            sa.Column("skills_json", sa.JSON(), nullable=False),
            sa.Column("salary_min", sa.Float(), nullable=True),
            sa.Column("salary_max", sa.Float(), nullable=True),
            sa.Column("salary_currency", sa.String(length=12), nullable=True),
            sa.Column("vacancies_stated", sa.Integer(), nullable=True),
            sa.Column("apply_url", sa.String(length=1024), nullable=False),
            sa.Column("description_excerpt", sa.Text(), nullable=True),
            sa.Column("posted_at", sa.DateTime(), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.Column("missed_runs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("content_hash", sa.String(length=64), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    for ix_name, cols, unique in (
        ("ix_job_postings_source", ["source"], False),
        ("ix_job_postings_external_id", ["external_id"], False),
        ("ix_job_postings_title", ["title"], False),
        ("ix_job_postings_normalized_title", ["normalized_title"], False),
        ("ix_job_postings_location_city", ["location_city"], False),
        ("ix_job_postings_level", ["level"], False),
        ("ix_job_postings_role_family_id", ["role_family_id"], False),
        ("ix_job_postings_last_seen_at", ["last_seen_at"], False),
        ("ix_job_postings_is_active", ["is_active"], False),
        ("ix_job_postings_content_hash", ["content_hash"], False),
        ("ix_job_postings_active_family_city", ["is_active", "role_family_id", "location_city"], False),
        ("uq_job_postings_source_external_id", ["source", "external_id"], True),
    ):
        if context.is_offline_mode() or not _has_index("job_postings", ix_name):
            op.create_index(ix_name, "job_postings", cols, unique=unique)

    # 3. role_market_stats
    if not _has_table("role_market_stats"):
        op.create_table(
            "role_market_stats",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("role_family_id", sa.String(length=64), sa.ForeignKey("role_families.id", ondelete="CASCADE"), nullable=False),
            sa.Column("city", sa.String(length=128), nullable=True),
            sa.Column("window", sa.String(length=16), nullable=False, server_default="30d"),
            sa.Column("open_postings", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("api_reported_total", sa.Integer(), nullable=True),
            sa.Column("count_basis", sa.String(length=32), nullable=False, server_default="db_active_postings"),
            sa.Column("new_last_7d", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("top_companies_json", sa.JSON(), nullable=False),
            sa.Column("top_skills_json", sa.JSON(), nullable=False),
            sa.Column("level_split_json", sa.JSON(), nullable=False),
            sa.Column("source_breakdown_json", sa.JSON(), nullable=False),
            sa.Column("city_breakdown_json", sa.JSON(), nullable=False),
            sa.Column("median_salary", sa.Float(), nullable=True),
            sa.Column("salary_currency", sa.String(length=12), nullable=True),
            sa.Column("computed_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    for ix_name, cols in (
        ("ix_role_market_stats_role_family_id", ["role_family_id"]),
        ("ix_role_market_stats_family_city", ["role_family_id", "city"]),
    ):
        if context.is_offline_mode() or not _has_index("role_market_stats", ix_name):
            op.create_index(ix_name, "role_market_stats", cols)

    # 4. ingestion_runs
    if not _has_table("ingestion_runs"):
        op.create_table(
            "ingestion_runs",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("source", sa.String(length=40), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="RUNNING"),
            sa.Column("fetched", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("inserted", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("deactivated", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("api_reported_total", sa.Integer(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if context.is_offline_mode() or not _has_index("ingestion_runs", "ix_ingestion_runs_source"):
        op.create_index("ix_ingestion_runs_source", "ingestion_runs", ["source"])

    # 5. unmet_role_demand
    if not _has_table("unmet_role_demand"):
        op.create_table(
            "unmet_role_demand",
            sa.Column("role_family_id", sa.String(length=64), sa.ForeignKey("role_families.id", ondelete="CASCADE"), nullable=False),
            sa.Column("views_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_viewed_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("role_family_id"),
        )

    # 6. jobs.is_legacy
    if context.is_offline_mode() or (_has_table("jobs") and not _has_column("jobs", "is_legacy")):
        with op.batch_alter_table("jobs") as batch_op:
            batch_op.add_column(sa.Column("is_legacy", sa.Boolean(), nullable=False, server_default=sa.text("false")))

    # 7. sessions.role_family_id
    if context.is_offline_mode() or (_has_table("sessions") and not _has_column("sessions", "role_family_id")):
        with op.batch_alter_table("sessions") as batch_op:
            batch_op.add_column(sa.Column("role_family_id", sa.String(length=64), nullable=True))
            batch_op.create_foreign_key("fk_sessions_role_family_id", "role_families", ["role_family_id"], ["id"], ondelete="SET NULL")
            batch_op.create_index("ix_sessions_role_family_id", ["role_family_id"])

    # 8. processing_jobs: allow session_id NULL for MARKET_INGEST jobs + payload_json
    if context.is_offline_mode() or _has_table("processing_jobs"):
        if context.is_offline_mode() or _has_index("processing_jobs", "uq_processing_jobs_one_active_per_session"):
            op.drop_index("uq_processing_jobs_one_active_per_session", table_name="processing_jobs")

        with op.batch_alter_table("processing_jobs") as batch_op:
            if context.is_offline_mode() or not _has_column("processing_jobs", "payload_json"):
                batch_op.add_column(sa.Column("payload_json", sa.JSON(), nullable=True))
            batch_op.alter_column("session_id", existing_type=sa.String(length=64), nullable=True)

        op.create_index(
            "uq_processing_jobs_one_active_per_session",
            "processing_jobs",
            ["session_id"],
            unique=True,
            postgresql_where=sa.text(_NEW_ACTIVE_PREDICATE),
            sqlite_where=sa.text(_NEW_ACTIVE_PREDICATE),
        )
        _restore_sessionless_jobs()


def downgrade() -> None:
    if context.is_offline_mode() or _has_table("processing_jobs"):
        _archive_sessionless_jobs()
        if context.is_offline_mode() or _has_index("processing_jobs", "uq_processing_jobs_one_active_per_session"):
            op.drop_index("uq_processing_jobs_one_active_per_session", table_name="processing_jobs")
        with op.batch_alter_table("processing_jobs") as batch_op:
            if context.is_offline_mode() or _has_column("processing_jobs", "payload_json"):
                batch_op.drop_column("payload_json")
            batch_op.alter_column("session_id", existing_type=sa.String(length=64), nullable=False)
        op.create_index(
            "uq_processing_jobs_one_active_per_session",
            "processing_jobs",
            ["session_id"],
            unique=True,
            postgresql_where=sa.text(_OLD_ACTIVE_PREDICATE),
            sqlite_where=sa.text(_OLD_ACTIVE_PREDICATE),
        )

    if context.is_offline_mode() or _has_column("sessions", "role_family_id"):
        with op.batch_alter_table("sessions") as batch_op:
            if context.is_offline_mode() or _has_index("sessions", "ix_sessions_role_family_id"):
                batch_op.drop_index("ix_sessions_role_family_id")
            batch_op.drop_constraint("fk_sessions_role_family_id", type_="foreignkey")
            batch_op.drop_column("role_family_id")

    if context.is_offline_mode() or _has_column("jobs", "is_legacy"):
        with op.batch_alter_table("jobs") as batch_op:
            batch_op.drop_column("is_legacy")

    for tbl in ("unmet_role_demand", "ingestion_runs", "role_market_stats", "job_postings", "role_families"):
        if context.is_offline_mode() or _has_table(tbl):
            op.drop_table(tbl)
