"""Persist GitHub evidence with the observation used for release decisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("observations", sa.Column("git_comparison", JSONB()))


def downgrade() -> None:
    op.drop_column("observations", "git_comparison")
