from datetime import datetime, timedelta
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from preflight.domain import Outcome, Policy


class ObservationWindow(BaseModel):
    window_start: AwareDatetime
    window_end: AwareDatetime


class PromotionProgress(BaseModel):
    stage_started_at: AwareDatetime
    window_end: AwareDatetime | None = None
    required: int
    observations: list[UUID] = Field(default_factory=list)

    @property
    def passed(self) -> int:
        return len(self.observations)


def promotion_progress(
    policy: Policy,
    outcome: Outcome,
    telemetry: dict,
    paused_at: str,
    previous: dict | None,
    observation_id: UUID,
) -> PromotionProgress:
    stage = datetime.fromisoformat(paused_at)
    progress = PromotionProgress(stage_started_at=stage, required=policy.consecutive_passes)
    if outcome != Outcome.PASS:
        return progress
    try:
        window = ObservationWindow.model_validate(telemetry)
        prior = PromotionProgress.model_validate(previous) if previous else None
    except ValidationError:
        return progress
    duration = timedelta(minutes=policy.window_minutes)
    if window.window_start < stage or window.window_end - window.window_start < duration:
        return progress
    progress.window_end = window.window_end
    progress.observations = [observation_id]
    if prior and prior.stage_started_at == stage and prior.window_end:
        if window.window_start < prior.window_end:
            # A repeated or overlapping scrape is the same evidence, even after a retry.
            if prior.passed < progress.required:
                return prior
            return PromotionProgress(stage_started_at=stage, required=progress.required)
        if window.window_start - prior.window_end < duration:
            progress.observations = [*prior.observations, observation_id][-progress.required :]
    return progress
