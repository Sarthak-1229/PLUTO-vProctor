"""Serialize active market refreshes across scheduler and admin processes."""
from alembic import op
import sqlalchemy as sa

revision = "0010_one_active_market_ingest"
down_revision = "0009_real_jobs"
branch_labels = None
depends_on = None

_INDEX = "uq_processing_jobs_active_market_ingest"
_ACTIVE = sa.text("kind = 'MARKET_INGEST' AND status IN ('QUEUED', 'RUNNING', 'RETRYING')")


def upgrade() -> None:
    # Existing duplicate work must be reconciled explicitly, never discarded.
    op.create_index(_INDEX, "processing_jobs", ["kind"], unique=True,
                    postgresql_where=_ACTIVE, sqlite_where=_ACTIVE)


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="processing_jobs")
