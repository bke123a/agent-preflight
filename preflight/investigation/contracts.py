from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

AgentRole = Literal["telemetry", "changes", "history"]
Signal = Literal["canary_errors", "canary_latency", "payment_timeout", "shared_dependency"]


class ErrorCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: Literal["compare_error_outcomes"]
    status_code: int | None = Field(default=None, ge=500, le=599)
    error_reason: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")


class MetricsScope(BaseModel):
    namespace: str = Field(max_length=63, pattern=r"^[a-z0-9-]+$")
    job: str = Field(min_length=1, max_length=100)
    metric: str = Field(max_length=120, pattern=r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
    start: AwareDatetime
    end: AwareDatetime


class ErrorRow(BaseModel):
    status_code: int
    error_reason: str
    stable: float
    canary: float


class ToolResult(BaseModel):
    request: ErrorCheck
    status: Literal["supports", "not_supported", "missing", "unavailable", "observed"]
    summary: str
    scope: MetricsScope | None = None
    rows: list[ErrorRow] = Field(default_factory=list)
    stable_requests: float | None = None
    canary_requests: float | None = None
    elapsed_ms: int | None = None
    task_id: str | None = None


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
    model_diff_enabled: bool = False
    signals: list[Signal] = Field(default_factory=list, max_length=6)
    dependencies: list[str] = Field(default_factory=list, max_length=12)
    task: Literal["collect", "check_cohorts", "check_error_outcomes"] = "collect"
    metrics_scope: MetricsScope | None = None
    error_check: ErrorCheck | None = None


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
    tool_result: ToolResult | None = None


class Investigation(BaseModel):
    trace_id: str
    findings: list[Finding]
    follow_up: list[str]
    assessment: str
    verification: Finding | None = None
    model_status: Literal["disabled", "generated", "unavailable"] = "disabled"
    synthesis: str | None = None
    synthesis_citations: list[Citation] = Field(default_factory=list)
    model_diff_status: Literal["disabled", "available", "missing", "unavailable"] = "disabled"
    model_next_check: str | None = None
    model_tool_request: ErrorCheck | None = None
    tool_result: ToolResult | None = None
