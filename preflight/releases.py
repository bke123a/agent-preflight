from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from preflight.domain import ActionStatus, JobKind, JobStatus, Policy, ReleaseStatus
from preflight.models import Action, Bootstrap, Event, Job, Observation, Release, ReplayRollout
from preflight.scenarios import SCENARIOS, STAGE_WEIGHTS, Scenario


class Missing(Exception):
    pass


class Conflict(Exception):
    pass


def record(
    db: Session, release: Release, kind: str, message: str, actor: str = "system", **details
) -> None:
    db.add(Event(release_id=release.id, kind=kind, message=message, actor=actor, details=details))


def enqueue(
    db: Session,
    release: Release,
    kind: JobKind,
    action: Action | None = None,
    *,
    delay: timedelta = timedelta(),
) -> None:
    db.add(
        Job(
            release_id=release.id,
            kind=kind,
            action_id=action.id if action else None,
            status=JobStatus.QUEUED,
            weight=release.weight,
            generation=release.generation,
            available_at=func.clock_timestamp() + delay,
        )
    )


def enqueue_assessment(db: Session, release: Release, sample_seconds: int) -> None:
    delay = 0
    if release.target:
        policy = Policy.model_validate(release.policy)
        delay = max(sample_seconds, policy.minimum_observation_seconds)
        if policy.consecutive_passes > 1:
            delay = max(delay, policy.window_minutes * 60)
    enqueue(db, release, JobKind.ASSESS, delay=timedelta(seconds=delay))


def set_status(db: Session, release: Release, status: ReleaseStatus) -> None:
    release.status = status
    release.updated_at = db.scalar(select(func.clock_timestamp()))


def create_release(db: Session, scenario: Scenario, actor: str = "system") -> Release:
    release = Release(
        scenario=scenario.key,
        service=scenario.service,
        environment="沙箱环境",
        stable_revision=scenario.stable_revision,
        canary_revision=scenario.canary_revision,
        status=ReleaseStatus.ANALYZING,
        weight=STAGE_WEIGHTS[0],
        generation=0,
        policy=Policy().model_dump(mode="json"),
    )
    db.add(release)
    db.flush()
    db.add(
        ReplayRollout(
            release_id=release.id,
            revision=release.canary_revision,
            weight=release.weight,
            generation=release.generation,
        )
    )
    record(
        db,
        release,
        "release_created",
        f"检测到 {release.service} 灰度发布。",
        actor,
        revision=release.canary_revision,
        weight=release.weight,
    )
    enqueue(db, release, JobKind.ASSESS)
    return release


def bootstrap(db: Session) -> None:
    marker = db.scalar(
        insert(Bootstrap).values(key="replay-v1").on_conflict_do_nothing().returning(Bootstrap.key)
    )
    if marker is not None:
        for scenario in SCENARIOS.values():
            create_release(db, scenario)


def lock_release(db: Session, release_id: UUID) -> Release:
    release = db.scalar(
        select(Release)
        .where(Release.id == release_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if release is None:
        raise Missing("找不到这条发布记录。")
    return release


def decide_action(
    db: Session,
    release_id: UUID,
    action_id: UUID,
    observation_id: UUID,
    decision: str,
    actor: str,
    note: str,
    validate_target=None,
    evidence_version: str | None = None,
) -> Action:
    release = lock_release(db, release_id)
    action = db.get(Action, action_id)
    if action is None or action.release_id != release.id:
        raise Missing("找不到这项审批。")
    if action.observation_id != observation_id:
        raise Conflict("证据版本已变化，请刷新后重新确认。")
    if action.decision is not None:
        if (action.decision, action.decided_by, action.decision_note) == (decision, actor, note):
            return action
        raise Conflict("此审批已由负责人处理。")
    if (
        action.status != ActionStatus.PENDING
        or release.status != ReleaseStatus.APPROVAL
        or release.generation != action.expected_generation
        or release.weight != action.expected_weight
        or release.canary_revision != action.revision
    ):
        raise Conflict("发布阶段或版本已变化，请刷新审批。")
    observation = db.get_one(Observation, observation_id)
    if observation.evidence_version != evidence_version:
        raise Conflict("调查证据已更新，请刷新后重新查看并确认。")
    if release.target and validate_target:
        validate_target(release, action)

    action.decision = decision
    action.decided_by = actor
    action.decision_note = note
    if decision == "approve":
        action.status = ActionStatus.QUEUED
        set_status(db, release, ReleaseStatus.EXECUTING)
        enqueue(db, release, JobKind.EXECUTE, action)
        message = (
            "负责人批准中止灰度，动作已入队。"
            if action.kind == "abort"
            else "负责人批准推进灰度，动作已入队。"
        )
    else:
        action.status = ActionStatus.REJECTED
        set_status(db, release, ReleaseStatus.PAUSED)
        message = "负责人保留当前灰度阶段。"
    record(
        db,
        release,
        "approval_" + decision,
        message,
        actor,
        action_id=str(action.id),
        observation_id=str(observation_id),
        policy_version=release.policy["version"],
        evidence_version=evidence_version,
        note=note,
    )
    return action


def reassess(db: Session, release_id: UUID, actor: str = "release-owner") -> Release:
    release = lock_release(db, release_id)
    if release.status != ReleaseStatus.PAUSED:
        raise Conflict("当前状态下无法重新采样。")
    set_status(db, release, ReleaseStatus.ANALYZING)
    enqueue(db, release, JobKind.ASSESS)
    record(db, release, "assessment_requested", "值班人员请求重新采样。", actor)
    return release
