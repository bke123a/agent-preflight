import logging
import re
from dataclasses import asdict
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preflight.domain import ActionStatus, JobKind, Policy, ReleaseStatus
from preflight.live.kube import DependencyUnavailable, TargetMissing
from preflight.live.rollout import Argo, ServiceTarget, Stage
from preflight.models import Action, Release
from preflight.releases import enqueue, record, set_status

logger = logging.getLogger(__name__)
TERMINAL = (ReleaseStatus.PROMOTED, ReleaseStatus.ABORTED, ReleaseStatus.SUPERSEDED)


def configured_target(settings) -> ServiceTarget:
    repo = settings.github_repository
    if repo and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("PREFLIGHT_GITHUB_REPOSITORY must use owner/repository")
    return ServiceTarget(
        namespace=settings.rollout_namespace,
        name=settings.rollout_name,
        route=settings.rollout_route,
        canary_service=settings.rollout_canary_service,
        stable_service=settings.rollout_stable_service,
        container=settings.rollout_container,
        repository=repo,
        dependencies=tuple(settings.rollout_dependencies),
    )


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


def sync_rollout(db: Session, argo: Argo, sample_seconds: int) -> None:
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
            create_live_release(db, argo.target, stage, sample_seconds)
        return
    if release.status in (*TERMINAL, ReleaseStatus.EXECUTING):
        return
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
        enqueue_sample(db, release, sample_seconds)
        record(db, release, "stage_discovered", "检测到新的灰度暂停阶段。", weight=release.weight)


def binding(target: ServiceTarget, stage: Stage) -> dict:
    return {**asdict(target), **stage.binding()}


def enqueue_sample(db: Session, release: Release, sample_seconds: int) -> None:
    enqueue(db, release, JobKind.ASSESS, delay=timedelta(seconds=sample_seconds))


def create_live_release(
    db: Session, target: ServiceTarget, stage: Stage, sample_seconds: int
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
        policy=Policy(
            version="kubernetes-checkout-v1", window_minutes=2, minimum_requests=30
        ).model_dump(mode="json"),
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
    enqueue_sample(db, release, sample_seconds)


def safe_sync(sessions, argo: Argo, sample_seconds: int) -> None:
    try:
        with sessions.begin() as db:
            sync_rollout(db, argo, sample_seconds)
    except (DependencyUnavailable, KeyError, ValueError, StopIteration) as error:
        logger.warning("Rollout discovery will retry: %s", error)
