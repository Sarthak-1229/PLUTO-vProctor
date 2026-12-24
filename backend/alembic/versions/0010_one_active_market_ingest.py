"""Serialize active market refreshes across scheduler and admin processes."""
from alembic import context, op
import sqlalchemy as sa

revision = "0010_one_active_market_ingest"
down_revision = "0009_real_jobs"
branch_labels = None
depends_on = None

_INDEX = "uq_processing_jobs_active_market_ingest"
_ACTIVE = sa.text("kind = 'MARKET_INGEST' AND status IN ('QUEUED', 'RUNNING', 'RETRYING')")


def upgrade() -> None:
    # A restored SQLite snapshot can have ORM-created tables but no revision stamp.
    if not context.is_offline_mode() and op.get_bind().dialect.name == "sqlite":
        for index in sa.inspect(op.get_bind()).get_indexes("processing_jobs"):
            if index["name"] != _INDEX:
                continue
            predicate = index.get("dialect_options", {}).get("sqlite_where")
            if (index["unique"] and index["column_names"] == ["kind"]
                    and str(predicate).strip() == str(_ACTIVE)):
                return
            raise RuntimeError(f"Conflicting SQLite index definition: {_INDEX}")

    # Existing duplicate work must be reconciled explicitly, never discarded.
    op.create_index(_INDEX, "processing_jobs", ["kind"], unique=True,
                    postgresql_where=_ACTIVE, sqlite_where=_ACTIVE)


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="processing_jobs")
