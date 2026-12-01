"""Track Kubernetes release identities without rewriting existing replay records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "releases", sa.Column("source", sa.String(16), nullable=False, server_default="replay")
    )
    op.add_column("releases", sa.Column("external_key", sa.String(64)))
    op.add_column("releases", sa.Column("target", postgresql.JSONB()))
    op.create_unique_constraint("uq_releases_external_key", "releases", ["external_key"])


def downgrade() -> None:
    op.drop_constraint("uq_releases_external_key", "releases", type_="unique")
    op.drop_column("releases", "target")
    op.drop_column("releases", "external_key")
    op.drop_column("releases", "source")
