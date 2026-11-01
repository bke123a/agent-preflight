from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

AgentRole = Literal["telemetry", "changes", "history"]
Signal = Literal["canary_errors", "canary_latency", "payment_timeout", "shared_dependency"]


class InvestigationRequest(BaseModel):
    release_id: UUID
    observation_id: UUID
    service: str
    knowledge_scope: str = ""
    stable_revision: str
    canary_revision: str
    telemetry: dict
    changes: list[dict]
    git_comparison: dict | None = None
    signals: list[Signal] = Field(default_factory=list, max_length=6)
    dependencies: list[str] = Field(default_factory=list, max_length=12)
    task: Literal["collect", "check_cohorts"] = "collect"


class Citation(BaseModel):
    title: str
    reference: str
    excerpt: str
    version: str | None = None


class Finding(BaseModel):
    role: AgentRole
    state: Literal["done", "unavailable"]
    summary: str
    signals: list[Signal] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    follow_up: list[str] = Field(default_factory=list)
    task_id: str | None = None
    elapsed_ms: int | None = None
    degraded: bool = False


class Investigation(BaseModel):
    trace_id: str
    findings: list[Finding]
    follow_up: list[str]
    assessment: str
    verification: Finding | None = None
    model_status: Literal["disabled", "generated", "unavailable"] = "disabled"
    synthesis: str | None = None
    synthesis_citations: list[Citation] = Field(default_factory=list)
