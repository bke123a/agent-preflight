import json
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class PublishRequest(Base):
    __tablename__ = "publish_requests"
    __table_args__ = (Index("ix_publish_target", "namespace", "service", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    namespace: Mapped[str] = mapped_column(String(40))
    service: Mapped[str] = mapped_column(String(80))
    actor: Mapped[str] = mapped_column(String(80))
    uid: Mapped[str] = mapped_column(String(80))
    generation: Mapped[int]
    image: Mapped[str] = mapped_column(String(512))
    commit: Mapped[str] = mapped_column(String(40))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Release(Base):
    __tablename__ = "releases"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    scenario: Mapped[str] = mapped_column(String(40))
    source: Mapped[str] = mapped_column(String(16), server_default="replay")
    external_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    target: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    service: Mapped[str] = mapped_column(String(80))
    environment: Mapped[str] = mapped_column(String(40))
    stable_revision: Mapped[str] = mapped_column(String(32))
    canary_revision: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24))
    weight: Mapped[int]
    generation: Mapped[int]
    policy: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Observation(Base):
    __tablename__ = "observations"
    __table_args__ = (Index("ix_observations_release_created", "release_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"))
    weight: Mapped[int]
    generation: Mapped[int]
    outcome: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str] = mapped_column(Text)
    checks: Mapped[list[str]] = mapped_column(JSONB)
    telemetry: Mapped[dict[str, Any]] = mapped_column(JSONB)
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    git_comparison: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    investigation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def evidence_version(self) -> str | None:
        if self.investigation is None:
            return None
        content = json.dumps(self.investigation, sort_keys=True, separators=(",", ":"))
        return sha256(content.encode()).hexdigest()


class Action(Base):
    __tablename__ = "actions"
    __table_args__ = (Index("ix_actions_release_created", "release_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"))
    observation_id: Mapped[UUID] = mapped_column(ForeignKey("observations.id"))
    kind: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24))
    revision: Mapped[str] = mapped_column(String(32))
    expected_generation: Mapped[int]
    expected_weight: Mapped[int]
    decided_by: Mapped[str | None] = mapped_column(String(80))
    decision: Mapped[str | None] = mapped_column(String(16))
    decision_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claim", "status", "available_at", "lease_until"),
        CheckConstraint("attempts >= 0"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"))
    action_id: Mapped[UUID | None] = mapped_column(ForeignKey("actions.id"), unique=True)
    observation_id: Mapped[UUID | None] = mapped_column(ForeignKey("observations.id"), unique=True)
    kind: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16))
    generation: Mapped[int]
    weight: Mapped[int]
    attempts: Mapped[int] = mapped_column(default=0)
    lease_token: Mapped[UUID | None]
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_events_release_id", "release_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"))
    kind: Mapped[str] = mapped_column(String(40))
    actor: Mapped[str] = mapped_column(String(80))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReplayRollout(Base):
    __tablename__ = "replay_rollouts"

    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"), primary_key=True)
    generation: Mapped[int]
    revision: Mapped[str] = mapped_column(String(32))
    weight: Mapped[int]


class ReplayReceipt(Base):
    __tablename__ = "replay_receipts"

    action_id: Mapped[UUID] = mapped_column(ForeignKey("actions.id"), primary_key=True)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"))
    generation: Mapped[int]
    weight: Mapped[int]


class Bootstrap(Base):
    __tablename__ = "bootstrap"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)


class PolicyRevision(Base):
    __tablename__ = "policy_revisions"
    __table_args__ = (Index("ix_policy_target_revision", "namespace", "service", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    namespace: Mapped[str] = mapped_column(String(40))
    service: Mapped[str] = mapped_column(String(80))
    policy: Mapped[dict[str, Any]] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
