import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import UUID, uuid4

from opentelemetry import trace
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from preflight.domain import (
    ActionKind,
    ActionStatus,
    Decision,
    JobKind,
    JobStatus,
    Outcome,
    Policy,
    ReleaseStatus,
)
from preflight.investigation.contracts import InvestigationRequest, MetricsScope
from preflight.investigation.graph import InvestigationFlow
from preflight.live.endpoint_gates import evaluate_window
from preflight.live.github import GitComparison, GitHub
from preflight.live.kube import DependencyUnavailable
from preflight.live.promotion import promotion_progress
from preflight.live.provenance import verify_source
from preflight.live.targets import Rollouts
from preflight.live.telemetry import Assessment, Prometheus
from preflight.models import Action, Job, Observation
from preflight.releases import enqueue, enqueue_assessment, lock_release, record, set_status
from preflight.replay import Applied, Command, ReplayPublisher, RolloutChanged
from preflight.scenarios import SCENARIOS, metrics, scenario_changes

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 4


@dataclass(frozen=True)
class Claim:
    id: UUID
    token: UUID
    kind: JobKind


def claim_job(
    db: Session, lease_seconds: int, investigation_lease_seconds: int | None = None
) -> Claim | None:
    now = db.scalar(select(func.clock_timestamp()))
    job = db.scalar(
        select(Job)
        .where(
            or_(
                and_(Job.status == JobStatus.QUEUED, Job.available_at <= now),
                and_(Job.status == JobStatus.RUNNING, Job.lease_until <= now),
            )
        )
        .order_by(Job.available_at, Job.created_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None
    job.status = JobStatus.RUNNING
    job.attempts += 1
    job.lease_token = uuid4()
    if job.kind == JobKind.INVESTIGATE and investigation_lease_seconds is not None:
        lease_seconds = max(lease_seconds, investigation_lease_seconds)
    job.lease_until = now + timedelta(seconds=lease_seconds)
    return Claim(job.id, job.lease_token, JobKind(job.kind))


def owned_job(db: Session, claim: Claim) -> Job | None:
    return db.scalar(
        select(Job)
        .where(
            Job.id == claim.id,
            Job.status == JobStatus.RUNNING,
            Job.lease_token == claim.token,
            Job.lease_until > func.clock_timestamp(),
        )
        .with_for_update()
    )


def finish_job(job: Job, status: JobStatus = JobStatus.SUCCEEDED) -> None:
    job.status = status
    job.lease_token = None
    job.lease_until = None


class Worker:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        lease_seconds: int,
        rollouts: Rollouts | None = None,
        prometheus: Prometheus | None = None,
        sample_seconds: int = 35,
        github: GitHub | None = None,
        investigation: InvestigationFlow | None = None,
        investigation_lease_seconds: int | None = None,
    ) -> None:
        self.sessions = sessions
        self.publisher = ReplayPublisher(sessions)
        self.lease_seconds = lease_seconds
        self.rollouts = rollouts
        self.prometheus = prometheus
        self.sample_seconds = sample_seconds
        self.github = github
        self.investigation = investigation
        self.investigation_lease_seconds = investigation_lease_seconds

    def claim(self) -> Claim | None:
        with self.sessions.begin() as db:
            return claim_job(db, self.lease_seconds, self.investigation_lease_seconds)

    def run_once(self) -> bool:
        claim = self.claim()
        if claim is None:
            return False
        self.process(claim)
        return True

    def process(self, claim: Claim) -> None:
        try:
            if claim.kind == JobKind.ASSESS:
                self.assess(claim)
            elif claim.kind == JobKind.INVESTIGATE:
                self.investigate(claim)
            else:
                prepared = self.prepare_execution(claim)
                if prepared is None:
                    return
                command, may_apply = prepared
                with trace.get_tracer(__name__).start_as_current_span("release.execute") as span:
                    span.set_attribute("preflight.release_id", str(command.release_id))
                    span.set_attribute("preflight.action_id", str(command.id))
                    if command.binding and self.rollouts is None:
                        raise DependencyUnavailable("Argo integration is disabled")
                    publisher = (
                        self.rollouts.for_binding(command.binding)
                        if command.binding
                        else self.publisher
                    )
                    receipt = publisher.receipt(command)
                    if receipt is None and may_apply:
                        receipt = publisher.apply(command)
                    trace_id = format(span.get_span_context().trace_id, "032x")
                if receipt is None:
                    self.fail(claim, "等待发布控制器确认动作。", retryable=bool(command.binding))
                else:
                    self.confirm(claim, receipt, trace_id)
        except RolloutChanged:
            self.fail(claim, "目标发布版本或阶段已变化，动作需要人工核实。", retryable=False)
        except Exception:
            logger.exception("Background job failed", extra={"job_id": str(claim.id)})
            self.fail(claim, "后台任务暂时无法完成。")

    def observe(self, claim: Claim) -> Assessment | None:
        with self.sessions.begin() as db:
            job = owned_job(db, claim)
            if job is None:
                return None
            release = lock_release(db, job.release_id)
            if self.skip_assessment(db, job, release):
                return None
            policy = Policy.model_validate(release.policy)
            target = release.target
            scenario_key = release.scenario
        if target:
            if self.prometheus is None:
                raise DependencyUnavailable("Prometheus integration is disabled")
            serving_pods = None
            if target.get("scrape_max_age_seconds") is not None:
                if self.rollouts is None:
                    raise DependencyUnavailable("Argo integration is disabled")
                serving_pods = self.rollouts.for_binding(target).serving_pods()
            assessment = self.prometheus.observe(target, policy, serving_pods=serving_pods)
            if self.github:
                argo = self.rollouts.for_binding(target) if self.rollouts else None
                evidence = verify_source(argo, target, serving_pods) if argo else None
                if (
                    argo
                    and argo.target.source_revisions is not None
                    and evidence.state != "verified"
                ):
                    comparison = GitComparison(
                        state="missing",
                        repository=argo.target.repository,
                        base=target["stable"].get("commit", ""),
                        head=target["canary"].get("commit", ""),
                    )
                    return replace(
                        assessment,
                        changes=[],
                        git_comparison=comparison.model_copy(update={"provenance": evidence}),
                    )
                comparison = self.github.compare(target)
                return replace(
                    assessment,
                    git_comparison=comparison.model_copy(update={"provenance": evidence}),
                )
            return assessment
        scenario = SCENARIOS[scenario_key]
        return Assessment(
            scenario.stable,
            scenario.canary,
            metrics(scenario, policy.window_minutes),
            scenario_changes(scenario),
        )

    def skip_assessment(self, db, job, release) -> bool:
        if (release.generation, release.weight, release.status) != (
            job.generation,
            job.weight,
            ReleaseStatus.ANALYZING,
        ):
            finish_job(job)
            return True
        if job.attempts > MAX_ATTEMPTS:
            finish_job(job, JobStatus.FAILED)
            set_status(db, release, ReleaseStatus.NEEDS_REVIEW)
            record(db, release, "job_failed", "指标评估达到重试上限，请人工核实。")
            return True
        return False

    def assess(self, claim: Claim) -> None:
        assessment = self.observe(claim)
        if assessment is None:
            return
        with self.sessions.begin() as db:
            job = owned_job(db, claim)
            if job is None:
                return
            release = lock_release(db, job.release_id)
            if self.skip_assessment(db, job, release):
                return

            policy = Policy.model_validate(release.policy)
            decision = evaluate_window(
                policy, assessment.stable, assessment.canary, assessment.telemetry
            )
            if assessment.unavailable:
                decision = Decision(
                    outcome=Outcome.INSUFFICIENT,
                    reason=assessment.unavailable,
                    checks=["检查新旧版本采集目标和 Prometheus 可用性后重新采样。"],
                )
            target = release.target or {}
            telemetry = assessment.telemetry
            progress = None
            observation_id = uuid4()
            if target and policy.consecutive_passes > 1:
                previous = db.scalar(
                    select(Observation.telemetry)
                    .where(
                        Observation.release_id == release.id,
                        Observation.generation == release.generation,
                    )
                    .order_by(Observation.created_at.desc(), Observation.id.desc())
                    .limit(1)
                )
                progress = promotion_progress(
                    policy,
                    decision.outcome,
                    telemetry,
                    target["paused_at"],
                    (previous or {}).get("promotion_progress"),
                    observation_id,
                )
                telemetry = {
                    **telemetry,
                    "promotion_progress": {
                        **progress.model_dump(mode="json"),
                        "passed": progress.passed,
                    },
                }
            observation = Observation(
                id=observation_id,
                release_id=release.id,
                weight=release.weight,
                generation=release.generation,
                outcome=decision.outcome,
                reason=decision.reason,
                checks=decision.checks,
                telemetry=telemetry,
                changes=assessment.changes,
                git_comparison=(
                    assessment.git_comparison.model_dump(mode="json")
                    if assessment.git_comparison
                    else None
                ),
            )
            db.add(observation)
            db.flush()
            record(
                db,
                release,
                "assessment_finished",
                decision.reason,
                outcome=decision.outcome,
                weight=release.weight,
                observation_id=str(observation.id),
            )

            regression = decision.outcome == Outcome.REGRESSION
            if regression and self.investigation:
                db.add(
                    Job(
                        release_id=release.id,
                        observation_id=observation.id,
                        kind=JobKind.INVESTIGATE,
                        status=JobStatus.QUEUED,
                        generation=release.generation,
                        weight=release.weight,
                    )
                )
            argo = (
                self.rollouts.clients.get((release.environment, release.service))
                if self.rollouts
                else None
            )
            observe_only = target.get("observe_only") or (argo and argo.target.observe_only)
            collecting = (
                progress is not None
                and decision.outcome == Outcome.PASS
                and progress.passed < progress.required
            )
            if collecting:
                enqueue_assessment(db, release, self.sample_seconds)
                record(
                    db,
                    release,
                    "promotion_waiting",
                    "等待后续独立观察窗口。",
                    passed=progress.passed,
                    required=progress.required,
                    observation_id=str(observation.id),
                )
            elif observe_only:
                set_status(db, release, ReleaseStatus.PAUSED)
                record(
                    db,
                    release,
                    "observation_only",
                    "已记录评估建议，当前目标处于只读观察模式。",
                    recommended_action={Outcome.PASS: "promote", Outcome.REGRESSION: "abort"}.get(
                        decision.outcome, "hold"
                    ),
                    observation_id=str(observation.id),
                )
            elif decision.outcome == Outcome.INSUFFICIENT:
                set_status(db, release, ReleaseStatus.PAUSED)
            else:
                requires_approval = regression or not policy.auto_promote
                action = Action(
                    release_id=release.id,
                    observation_id=observation.id,
                    kind=ActionKind.ABORT if regression else ActionKind.PROMOTE,
                    status=ActionStatus.PENDING if requires_approval else ActionStatus.QUEUED,
                    revision=release.canary_revision,
                    expected_generation=release.generation,
                    expected_weight=release.weight,
                )
                db.add(action)
                db.flush()
                if requires_approval:
                    set_status(db, release, ReleaseStatus.APPROVAL)
                    record(db, release, "approval_requested", "已暂停继续放量，等待负责人审批。")
                else:
                    set_status(db, release, ReleaseStatus.EXECUTING)
                    enqueue(db, release, JobKind.EXECUTE, action)
                    record(
                        db,
                        release,
                        "policy_approved",
                        "发布策略批准推进一个灰度阶段。",
                        policy_version=policy.version,
                        observation_id=str(observation.id),
                    )
            finish_job(job)

    def investigate(self, claim: Claim) -> None:
        if self.investigation is None:
            self.fail(claim, "调查服务尚未配置。", retryable=False)
            return
        with self.sessions.begin() as db:
            job = owned_job(db, claim)
            if job is None:
                return
            release = lock_release(db, job.release_id)
            observation = db.get_one(Observation, job.observation_id)
            target = release.target or {}
            telemetry = observation.telemetry
            scope = None
            if (
                target.get("error_breakdown_metric")
                and telemetry.get("window_start")
                and telemetry.get("window_end")
            ):
                scope = MetricsScope(
                    namespace=target["namespace"],
                    job=target.get("metrics_job", "checkout"),
                    metric=target["error_breakdown_metric"],
                    start=telemetry["window_start"],
                    end=telemetry["window_end"],
                )
            request = InvestigationRequest(
                release_id=release.id,
                observation_id=observation.id,
                service=release.service,
                knowledge_scope=f"{release.environment}/{release.service}",
                stable_revision=release.stable_revision,
                canary_revision=release.canary_revision,
                dependencies=(release.target or {}).get("dependencies", []),
                telemetry=telemetry,
                changes=observation.changes,
                git_comparison=observation.git_comparison,
                model_diff_enabled=(release.target or {}).get("model_diff_enabled", False),
                metrics_scope=scope,
            )
        result = self.investigation.run(request)
        with self.sessions.begin() as db:
            job = owned_job(db, claim)
            if job is None:
                return
            release = lock_release(db, job.release_id)
            observation = db.get_one(Observation, job.observation_id)
            observation.investigation = result.model_dump(mode="json")
            finish_job(job)
            record(
                db,
                release,
                "investigation_finished",
                "已保存多 Agent 调查证据。",
                observation_id=str(observation.id),
                trace_id=result.trace_id,
            )

    def prepare_execution(self, claim: Claim) -> tuple[Command, bool] | None:
        with self.sessions.begin() as db:
            job = owned_job(db, claim)
            if job is None:
                return None
            release = lock_release(db, job.release_id)
            action = db.get(Action, job.action_id)
            if action is None:
                finish_job(job, JobStatus.FAILED)
                set_status(db, release, ReleaseStatus.NEEDS_REVIEW)
                record(db, release, "job_failed", "发布任务找不到关联动作。")
                return None
            if (release.canary_revision, release.generation, release.weight, release.status) != (
                action.revision,
                action.expected_generation,
                action.expected_weight,
                ReleaseStatus.EXECUTING,
            ):
                finish_job(job, JobStatus.FAILED)
                if action.status != ActionStatus.SUPERSEDED:
                    action.status = ActionStatus.NEEDS_REVIEW
                record(db, release, "job_failed", "控制面版本或阶段已变化，停止自动重试。")
                return None
            if action.status == ActionStatus.QUEUED:
                action.status = ActionStatus.RUNNING
                record(
                    db,
                    release,
                    "action_started",
                    "执行器已领取发布动作。",
                    action_id=str(action.id),
                )
            command = Command(
                action.id,
                release.id,
                ActionKind(action.kind),
                action.revision,
                action.expected_generation,
                action.expected_weight,
                release.target or {},
            )
            return command, job.attempts <= MAX_ATTEMPTS

    def confirm(self, claim: Claim, receipt: Applied, trace_id: str | None = None) -> None:
        with self.sessions.begin() as db:
            job = owned_job(db, claim)
            if job is None:
                return
            release = lock_release(db, job.release_id)
            action = db.get_one(Action, job.action_id)
            if release.status != ReleaseStatus.EXECUTING or action.status != ActionStatus.RUNNING:
                finish_job(job, JobStatus.FAILED)
                return
            release.weight = receipt.weight
            release.generation = receipt.generation
            action.status = ActionStatus.SUCCEEDED
            finish_job(job)
            if receipt.weight == 0:
                set_status(db, release, ReleaseStatus.ABORTED)
                message = (
                    "Argo 已中止灰度，Istio 路由配置已切回稳定版。"
                    if release.target
                    else "灰度已中止，流量已回到稳定版。"
                )
            elif receipt.weight == 100:
                set_status(db, release, ReleaseStatus.PROMOTED)
                message = (
                    "Argo 已将新版设为稳定版，Istio 路由已指向稳定服务。"
                    if release.target
                    else "新版已接收全部流量。"
                )
            else:
                set_status(db, release, ReleaseStatus.ANALYZING)
                message = f"灰度已推进到 {receipt.weight}%，开始下一阶段评估。"
                if receipt.binding and release.target:
                    release.target = {**release.target, **receipt.binding}
                enqueue_assessment(db, release, self.sample_seconds)
            record(
                db,
                release,
                "action_confirmed",
                message,
                action_id=str(action.id),
                weight=receipt.weight,
                attempt=job.attempts,
                trace_id=trace_id,
            )

    def fail(self, claim: Claim, reason: str, *, retryable: bool = True) -> None:
        with self.sessions.begin() as db:
            job = owned_job(db, claim)
            if job is None:
                return
            release = lock_release(db, job.release_id)
            if release.status == ReleaseStatus.SUPERSEDED:
                finish_job(job, JobStatus.FAILED)
                return
            if retryable and job.attempts < MAX_ATTEMPTS:
                finish_job(job, JobStatus.QUEUED)
                now = db.scalar(select(func.clock_timestamp()))
                job.available_at = now + timedelta(seconds=2**job.attempts)
                record(db, release, "job_retry", reason, attempt=job.attempts)
                return
            finish_job(job, JobStatus.FAILED)
            if job.kind == JobKind.INVESTIGATE:
                record(db, release, "investigation_failed", reason, attempt=job.attempts)
                return
            set_status(db, release, ReleaseStatus.NEEDS_REVIEW)
            if job.action_id:
                db.get_one(Action, job.action_id).status = ActionStatus.NEEDS_REVIEW
            record(db, release, "job_failed", reason, attempt=job.attempts)
