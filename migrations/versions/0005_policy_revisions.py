"""Store immutable rollout policy revisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "policy_revisions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("namespace", sa.String(40), nullable=False),
        sa.Column("service", sa.String(80), nullable=False),
        sa.Column("policy", JSONB(), nullable=False),
        sa.Column("actor", sa.String(80), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_policy_target_revision", "policy_revisions", ["namespace", "service", "id"])


def downgrade() -> None:
    op.drop_table("policy_revisions")
