from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from preflight.domain import ActionKind, ActionStatus, Outcome, Policy, ReleaseStatus
from preflight.investigation.contracts import Investigation
from preflight.live.github import GitComparison


class DatabaseView(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ReleaseItem(DatabaseView):
    id: UUID
    scenario: str
    source: Literal["replay", "kubernetes"]
    service: str
    environment: str
    stable_revision: str
    canary_revision: str
    status: ReleaseStatus
    weight: int
    created_at: datetime
    updated_at: datetime


class EventView(DatabaseView):
    id: int
    release_id: UUID
    kind: str
    actor: str
    message: str
    details: dict[str, Any]
    created_at: datetime


class AuditEntry(EventView):
    service: str


class ObservationView(DatabaseView):
    id: UUID
    weight: int
    outcome: Outcome
    reason: str
    checks: list[str]
    telemetry: dict[str, Any]
    changes: list[dict[str, Any]]
    git_comparison: GitComparison | None
    investigation: Investigation | None
    evidence_version: str | None
    created_at: datetime


class ActionView(DatabaseView):
    id: UUID
    observation_id: UUID
    kind: ActionKind
    status: ActionStatus
    revision: str
    expected_weight: int
    decided_by: str | None
    decision_note: str | None


class ReleaseDetail(ReleaseItem):
    observe_only: bool = False
    policy: Policy
    observation: ObservationView | None
    observations: list[ObservationView]
    action: ActionView | None
    events: list[EventView]


class ScenarioView(BaseModel):
    key: str
    service: str
    title: str
    description: str


class TargetCheck(BaseModel):
    name: str
    status: Literal["passed", "pending", "failed"]
    detail: str


class ReplayRequest(BaseModel):
    scenario: str = Field(min_length=1, max_length=40)


class ApprovalRequest(BaseModel):
    observation_id: UUID
    evidence_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=500)
