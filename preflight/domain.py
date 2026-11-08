from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReleaseStatus(StrEnum):
    ANALYZING = "analyzing"
    APPROVAL = "approval"
    EXECUTING = "executing"
    PAUSED = "paused"
    PROMOTED = "promoted"
    ABORTED = "aborted"
    NEEDS_REVIEW = "needs_review"
    SUPERSEDED = "superseded"


class Outcome(StrEnum):
    PASS = "pass"
    REGRESSION = "regression"
    INSUFFICIENT = "insufficient"


class ActionKind(StrEnum):
    PROMOTE = "promote"
    ABORT = "abort"


class ActionStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    NEEDS_REVIEW = "needs_review"
    SUPERSEDED = "superseded"


class JobKind(StrEnum):
    ASSESS = "assess"
    EXECUTE = "execute"
    INVESTIGATE = "investigate"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class MetricThresholds(BaseModel):
    model_config = ConfigDict(frozen=True)
    minimum_requests: int = Field(default=200, gt=0)
    max_error_rate: float = Field(default=2.0, gt=0, le=100)
    max_error_delta: float = Field(default=1.0, gt=0, le=100)
    max_latency_ratio: float = Field(default=1.5, gt=1)


class Policy(MetricThresholds):
    model_config = ConfigDict(frozen=True)
    version: str = Field(default="baseline-v1", pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}$")
    window_minutes: int = Field(default=15, gt=0)
    minimum_observation_seconds: int = Field(default=0, ge=0, le=3600)
    consecutive_passes: int = Field(default=1, ge=1, le=10)
    auto_promote: bool = True
    endpoint_gates: dict[str, MetricThresholds] = Field(default_factory=dict, max_length=10)

    @model_validator(mode="after")
    def validate_observation_window(self):
        if self.minimum_observation_seconds > self.window_minutes * 60:
            raise ValueError("Minimum observation time cannot exceed the window")
        if any(not name.strip() or len(name) > 160 for name in self.endpoint_gates):
            raise ValueError("Endpoint names must contain 1 to 160 characters")
        return self


class Cohort(BaseModel):
    requests: int = Field(ge=0)
    errors: int = Field(ge=0)
    p95_ms: int = Field(ge=0)

    @property
    def error_rate(self) -> float:
        if not self.requests:
            return 0
        return 100 * self.errors / self.requests


class Decision(BaseModel):
    outcome: Outcome
    reason: str
    checks: list[str]


def evaluate(policy: MetricThresholds, stable: Cohort, canary: Cohort) -> Decision:
    if min(stable.requests, canary.requests) < policy.minimum_requests:
        return Decision(
            outcome=Outcome.INSUFFICIENT,
            reason="新版请求样本不足，保持当前灰度比例。",
            checks=[f"新旧版本各需至少 {policy.minimum_requests} 条请求。"],
        )

    breaches = []
    if canary.error_rate > policy.max_error_rate:
        breaches.append(f"新版错误率超过 {policy.max_error_rate:g}%。")
    if canary.error_rate - stable.error_rate > policy.max_error_delta:
        breaches.append(f"新版错误率高出旧版超过 {policy.max_error_delta:g} 个百分点。")
    if canary.p95_ms > stable.p95_ms * policy.max_latency_ratio:
        breaches.append(f"新版 P95 延迟超过旧版的 {policy.max_latency_ratio:g} 倍。")

    if breaches:
        return Decision(
            outcome=Outcome.REGRESSION,
            reason="新版指标触发灰度阈值，建议中止发布。",
            checks=breaches,
        )

    return Decision(
        outcome=Outcome.PASS,
        reason="新旧版本样本充足，指标通过发布策略。",
        checks=["错误率、版本间错误率差值和 P95 延迟均在阈值内。"],
    )
