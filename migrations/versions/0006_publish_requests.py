"""Persist requests to start a Kubernetes rollout."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "publish_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("namespace", sa.String(40), nullable=False),
        sa.Column("service", sa.String(80), nullable=False),
        sa.Column("actor", sa.String(80), nullable=False),
        sa.Column("uid", sa.String(80), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("image", sa.String(512), nullable=False),
        sa.Column("commit", sa.String(40), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_publish_target", "publish_requests", ["namespace", "service", "created_at"])


def downgrade() -> None:
    op.drop_table("publish_requests")
