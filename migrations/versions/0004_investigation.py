"""Attach investigation jobs and artifacts to immutable evidence inputs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("observations", sa.Column("investigation", JSONB()))
    op.add_column("jobs", sa.Column("observation_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_jobs_observation_id", "jobs", "observations", ["observation_id"], ["id"]
    )
    op.create_unique_constraint("uq_jobs_observation_id", "jobs", ["observation_id"])


def downgrade() -> None:
    op.drop_constraint("uq_jobs_observation_id", "jobs", type_="unique")
    op.drop_constraint("fk_jobs_observation_id", "jobs", type_="foreignkey")
    op.drop_column("jobs", "observation_id")
    op.drop_column("observations", "investigation")
