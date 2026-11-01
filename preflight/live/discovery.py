import logging
from dataclasses import asdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preflight.domain import ActionStatus, Policy, ReleaseStatus
from preflight.live.kube import DependencyUnavailable, TargetMissing
from preflight.live.rollout import Argo, ServiceTarget, Stage
from preflight.live.targets import DEFAULT_POLICY
from preflight.models import Action, Release
from preflight.policies import active_policy
from preflight.releases import enqueue_assessment, record, set_status

logger = logging.getLogger(__name__)
TERMINAL = (ReleaseStatus.PROMOTED, ReleaseStatus.ABORTED, ReleaseStatus.SUPERSEDED)


def invalidate(db: Session, release: Release, reason: str) -> None:
    actions = db.scalars(
        select(Action).where(
            Action.release_id == release.id,
            Action.status.in_((ActionStatus.PENDING, ActionStatus.QUEUED, ActionStatus.RUNNING)),
        )
    )
    for action in actions:
        action.status = ActionStatus.SUPERSEDED
    set_status(db, release, ReleaseStatus.SUPERSEDED)
    record(db, release, "release_superseded", reason)


def sync_rollout(
    db: Session, argo: Argo, sample_seconds: int, default: Policy = DEFAULT_POLICY
) -> None:
    target = argo.target
    # One reconciler per rollout, including when worker processes are replicated.
    key = f"preflight/{target.namespace}/{target.name}"
    if not db.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(key, 0)))):
        return
    existing = db.scalars(
        select(Release)
        .where(
            Release.source == "kubernetes",
            Release.environment == target.namespace,
            Release.service == target.name,
            Release.status.not_in(TERMINAL),
        )
        .with_for_update()
    ).all()
    try:
        stage = argo.read()
    except TargetMissing as error:
        if str(error) == target.rollout.path:
            for release in existing:
                invalidate(db, release, "集群中的发布对象已删除。")
        return
    if stage is None:
        return

    for release in existing:
        if release.external_key != stage.key:
            invalidate(db, release, "集群已有新修订，先前的审批已失效。")

    release = db.scalar(select(Release).where(Release.external_key == stage.key).with_for_update())
    if release is None:
        if stage.can_assess:
            create_live_release(db, target, stage, sample_seconds, default)
        return
    if release.status in (*TERMINAL, ReleaseStatus.EXECUTING):
        return
    if target.observe_only and release.status == ReleaseStatus.APPROVAL:
        for action in db.scalars(
            select(Action).where(
                Action.release_id == release.id, Action.status == ActionStatus.PENDING
            )
        ):
            action.status = ActionStatus.SUPERSEDED
        set_status(db, release, ReleaseStatus.PAUSED)
        record(db, release, "observation_only", "目标已切换为只读观察，原审批已失效。")
    if stage.complete or (stage.aborted and stage.weight == 0):
        release.weight = 100 if stage.complete else 0
        set_status(db, release, ReleaseStatus.PROMOTED if stage.complete else ReleaseStatus.ABORTED)
        for action in db.scalars(
            select(Action).where(
                Action.release_id == release.id,
                Action.status == ActionStatus.PENDING,
            )
        ):
            action.status = ActionStatus.SUPERSEDED
        record(db, release, "rollout_reconciled", "已同步 Argo 的最终状态。", weight=release.weight)
        return
    if stage.can_assess and (
        stage.step != release.generation or stage.paused_at != release.target["paused_at"]
    ):
        release.target = binding(target, stage)
        release.weight = stage.weight
        release.generation = stage.step
        for action in db.scalars(
            select(Action).where(
                Action.release_id == release.id,
                Action.status == ActionStatus.PENDING,
            )
        ):
            action.status = ActionStatus.SUPERSEDED
        set_status(db, release, ReleaseStatus.ANALYZING)
        enqueue_assessment(db, release, sample_seconds)
        record(db, release, "stage_discovered", "检测到新的灰度暂停阶段。", weight=release.weight)


def binding(target: ServiceTarget, stage: Stage) -> dict:
    return {**asdict(target), **stage.binding()}


def create_live_release(
    db: Session, target: ServiceTarget, stage: Stage, sample_seconds: int, default: Policy
) -> None:
    release = Release(
        source="kubernetes",
        external_key=stage.key,
        target=binding(target, stage),
        scenario="live",
        service=target.name,
        environment=target.namespace,
        stable_revision=stage.stable.hash,
        canary_revision=stage.canary.hash,
        status=ReleaseStatus.ANALYZING,
        weight=stage.weight,
        generation=stage.step,
        policy=active_policy(db, target.namespace, target.name, default).model_dump(mode="json"),
    )
    db.add(release)
    db.flush()
    record(
        db,
        release,
        "release_created",
        "检测到 Kubernetes 灰度发布，开始采集指标。",
        stable=stage.stable.image,
        canary=stage.canary.image,
        weight=stage.weight,
    )
    enqueue_assessment(db, release, sample_seconds)


def safe_sync(sessions, argo: Argo, sample_seconds: int, default: Policy) -> None:
    try:
        with sessions.begin() as db:
            sync_rollout(db, argo, sample_seconds, default)
    except (DependencyUnavailable, KeyError, ValueError, StopIteration) as error:
        logger.warning("Rollout discovery will retry: %s", error)
