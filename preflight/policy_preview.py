from pydantic import BaseModel, ConfigDict, Field, ValidationError

from preflight.domain import Cohort, Decision, Outcome, Policy
from preflight.live.endpoint_gates import evaluate_window
from preflight.models import Observation


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    minimum_requests: int = Field(gt=0)
    max_error_rate: float = Field(gt=0, le=100)
    max_error_delta: float = Field(gt=0, le=100)
    max_latency_ratio: float = Field(gt=1)


class PolicyPreview(BaseModel):
    recorded_policy: str
    recorded_outcome: Outcome
    candidate: Decision


def preview_policy(
    recorded: Policy, observation: Observation, thresholds: Thresholds
) -> PolicyPreview:
    try:
        stable = Cohort.model_validate(observation.telemetry["stable"])
        canary = Cohort.model_validate(observation.telemetry["canary"])
    except (KeyError, ValidationError):
        stable = canary = None
    if observation.telemetry.get("collection_issue") or stable is None or canary is None:
        candidate = Decision(
            outcome=Outcome.INSUFFICIENT,
            reason="该快照缺少可信指标。",
            checks=[observation.telemetry.get("collection_issue") or "缺少新旧版本指标。"],
        )
    else:
        candidate_policy = recorded.model_copy(update=thresholds.model_dump())
        candidate = evaluate_window(candidate_policy, stable, canary, observation.telemetry)
    return PolicyPreview(
        recorded_policy=recorded.version,
        recorded_outcome=observation.outcome,
        candidate=candidate,
    )
