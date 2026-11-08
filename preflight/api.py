import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from preflight.auth import Authentication, Principal
from preflight.config import Settings
from preflight.database import connect
from preflight.domain import Policy, ReleaseStatus
from preflight.investigation.library import library_router
from preflight.investigation.memory import IncidentMemory
from preflight.investigation.reviews import IncidentDraft, IncidentReviews
from preflight.live.discovery import binding
from preflight.live.kube import DependencyUnavailable, Kubernetes, TargetMissing
from preflight.live.publishing import publish_router
from preflight.live.targets import Rollouts, configured_targets
from preflight.live.telemetry import Prometheus
from preflight.metrics import queue_metrics
from preflight.models import Action, Event, Observation, Release
from preflight.policies import active_policy, history, publish_policy
from preflight.policy_preview import PolicyPreview, Thresholds, preview_policy
from preflight.releases import (
    Conflict,
    Missing,
    bootstrap,
    create_release,
    decide_action,
    reassess,
)
from preflight.scenarios import SCENARIOS
from preflight.schemas import (
    ActionView,
    ApprovalRequest,
    AuditEntry,
    EventView,
    ObservationView,
    ReleaseDetail,
    ReleaseItem,
    ReplayRequest,
    ScenarioView,
    TargetCheck,
)


def create_app(
    sessions: sessionmaker[Session] | None = None, settings: Settings | None = None
) -> FastAPI:
    settings = settings or Settings()
    database = sessions if sessions is not None else connect(settings.database_url)
    auth = Authentication(settings)
    targets = configured_targets(settings) if settings.kubernetes_enabled else {}
    memory = IncidentMemory(connect(settings.knowledge_url)) if settings.knowledge_url else None
    reviews = IncidentReviews(memory) if memory else None

    def principal(authorization: str | None = Header(default=None)) -> Principal:
        return auth.authenticate(authorization)

    def authorized_release(db: Session, release_id: UUID, user: Principal, permission: str):
        release = db.get(Release, release_id)
        if release is None:
            raise Missing("找不到这条发布记录。")
        user.require(permission, release.environment, release.service)
        return release

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if settings.replay_enabled:
            with database.begin() as db:
                bootstrap(db)
        kube = None
        prometheus = None
        if settings.kubernetes_enabled:
            kube = Kubernetes(
                settings.kubernetes_url,
                settings.kubernetes_credentials,
                settings.cluster_timeout_seconds,
            )
            _app.state.rollouts = Rollouts.connect(kube, targets)
            prometheus = Prometheus(settings.prometheus_url, settings.cluster_timeout_seconds)
            _app.state.prometheus = prometheus
        try:
            yield
        finally:
            if kube:
                kube.close()
            if prometheus:
                prometheus.close()

    app = FastAPI(title="Agent Preflight", version="1.1.0", lifespan=lifespan)
    if memory:
        knowledge_targets = {
            f"{namespace}/{service}": list(target.dependencies)
            for (namespace, service), target in targets.items()
        }
        if settings.replay_enabled:
            knowledge_targets.update(
                {f"沙箱环境/{item.service}": [] for item in SCENARIOS.values()}
            )
        app.include_router(library_router(memory, principal, knowledge_targets))

    def check_target(release: Release, action: Action) -> None:
        rollouts = getattr(app.state, "rollouts", None)
        if rollouts is None:
            raise DependencyUnavailable("集群连接未配置。")
        argo = rollouts.for_binding(release.target)
        if argo.target.observe_only or release.target.get("observe_only", False):
            raise HTTPException(403, "该发布目标处于只读观察模式。")
        try:
            stage = argo.read()
        except TargetMissing as error:
            raise Conflict("集群中的发布对象已变化。") from error
        if (
            stage is None
            or stage.key != release.external_key
            or not stage.can_assess
            or (stage.step, stage.weight, stage.paused_at)
            != (
                action.expected_generation,
                action.expected_weight,
                release.target["paused_at"],
            )
        ):
            raise Conflict("集群的发布版本或阶段已变化，请刷新审批。")

    def transaction() -> Iterator[Session]:
        with database() as db:
            yield db

    app.include_router(publish_router(principal, transaction, targets))

    @app.exception_handler(Missing)
    async def missing(_request: Request, error: Missing) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(Conflict)
    async def conflict(_request: Request, error: Conflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(OperationalError)
    async def unavailable(_request: Request, _error: OperationalError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "数据库暂时不可用，请重试。"})

    @app.exception_handler(DependencyUnavailable)
    async def dependency_error(_request: Request, _error: DependencyUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "集群暂时无法核实，请稍后重试。"})

    @app.get("/api/health")
    def ready(db: Session = Depends(transaction)) -> dict[str, str]:
        db.execute(text("SELECT 1"))
        return {
            "status": "ready",
            "mode": "kubernetes" if settings.kubernetes_enabled else "replay",
        }

    @app.get("/metrics", include_in_schema=False)
    def metrics(db: Session = Depends(transaction)) -> Response:
        return Response(queue_metrics(db), media_type="text/plain; version=0.0.4")

    @app.get("/api/v1/scenarios")
    def scenarios(user: Principal = Depends(principal)) -> list[ScenarioView]:
        if not settings.replay_enabled:
            return []
        return [
            ScenarioView(
                key=item.key, service=item.service, title=item.title, description=item.description
            )
            for item in SCENARIOS.values()
            if user.allows("read", "沙箱环境", item.service)
            and user.allows("operate", "沙箱环境", item.service)
        ]

    @app.get("/api/auth/config")
    def auth_config() -> dict:
        return {
            "enabled": auth.jwks is not None,
            "issuer": settings.oidc_issuer,
            "client_id": settings.oidc_client_id,
            "scope": settings.oidc_scope,
            "incident_reviews": reviews is not None,
        }

    @app.get("/api/v1/me")
    def identity(user: Principal = Depends(principal)) -> dict:
        return {"actor": user.actor, "grants": user.grants}

    @app.get("/api/v1/targets")
    def list_targets(user: Principal = Depends(principal), db: Session = Depends(transaction)):
        return [
            {
                "namespace": namespace,
                "service": service,
                "observe_only": item.observe_only,
                "policy": active_policy(db, namespace, service, item.policy),
            }
            for (namespace, service), item in targets.items()
            if user.allows("read", namespace, service)
        ]

    def target_policy(namespace: str, service: str, user: Principal, permission: str) -> Policy:
        user.require(permission, namespace, service)
        target = targets.get((namespace, service))
        if target is None:
            raise Missing("找不到此灰度服务。")
        return target.policy

    @app.get("/api/v1/targets/{namespace}/{service}/checks")
    def target_checks(
        namespace: str,
        service: str,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ) -> list[TargetCheck]:
        default = target_policy(namespace, service, user, "read")
        target = targets[(namespace, service)]
        argo = app.state.rollouts.clients[(namespace, service)]
        policy = active_policy(db, namespace, service, default)
        db.rollback()
        try:
            stage = argo.read()
            if stage is None:
                return [
                    TargetCheck(name="发布对象", status="pending", detail="等待 Argo 同步修订。")
                ]
        except (TargetMissing, DependencyUnavailable, ValueError, KeyError, StopIteration):
            return [
                TargetCheck(
                    name="发布对象",
                    status="failed",
                    detail="检查 Rollout、ReplicaSet、Istio 路由与读取权限。",
                )
            ]
        checks = [TargetCheck(name="发布对象", status="passed", detail="已读取修订和 Istio 路由。")]
        if not stage.can_assess:
            checks.append(
                TargetCheck(
                    name="Prometheus",
                    status="pending",
                    detail="在灰度暂停阶段运行检查，可验证两版指标。",
                )
            )
            return checks
        try:
            pods = argo.serving_pods() if target.scrape_max_age_seconds is not None else None
            assessment = app.state.prometheus.observe(
                binding(argo.target, stage), policy, serving_pods=pods
            )
        except (DependencyUnavailable, ValueError, KeyError):
            checks.append(
                TargetCheck(
                    name="Prometheus",
                    status="failed",
                    detail="检查监控配置和 EndpointSlice 读取权限。",
                )
            )
        else:
            issue = assessment.unavailable
            too_early = not assessment.telemetry.get("window_start")
            sample_counts = (
                f"稳定版 {assessment.stable.requests} 个请求，"
                f"灰度版 {assessment.canary.requests} 个请求。"
            )
            sample_short = min(assessment.stable.requests, assessment.canary.requests) < (
                policy.minimum_requests
            )
            if issue:
                status = "pending" if too_early else "failed"
                detail = issue
            elif sample_short:
                status = "pending"
                detail = f"{sample_counts} 两版分别需要至少 {policy.minimum_requests} 个请求。"
            else:
                status = "passed"
                detail = sample_counts
            checks.append(TargetCheck(name="Prometheus", status=status, detail=detail))
        return checks

    @app.get("/api/v1/targets/{namespace}/{service}/policies")
    def policy_history(
        namespace: str,
        service: str,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ):
        default = target_policy(namespace, service, user, "read")
        return {
            "default": default,
            "revisions": list(db.scalars(history(namespace, service).limit(50))),
        }

    @app.post("/api/v1/targets/{namespace}/{service}/policies", status_code=201)
    def update_policy(
        namespace: str,
        service: str,
        policy: Policy,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ):
        default = target_policy(namespace, service, user, "configure")
        with db.begin():
            return publish_policy(db, namespace, service, policy, default, user.actor)

    @app.get("/api/v1/releases")
    def releases(
        status: ReleaseStatus | None = None,
        limit: int = Query(default=50, ge=1, le=100),
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ) -> list[ReleaseItem]:
        query = select(Release).order_by(Release.created_at.desc(), Release.id.desc()).limit(limit)
        if status:
            query = query.where(Release.status == status)
        return [
            ReleaseItem.model_validate(item) for item in db.scalars(user.filter_releases(query))
        ]

    @app.post("/api/v1/releases", status_code=201)
    def replay(
        payload: ReplayRequest,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ) -> ReleaseItem:
        if not settings.replay_enabled:
            raise Missing("此环境使用 Kubernetes 发布。")
        scenario = SCENARIOS.get(payload.scenario)
        if scenario is None:
            raise Missing("找不到该发布案例。")
        user.require("operate", "沙箱环境", scenario.service)
        with db.begin():
            return ReleaseItem.model_validate(create_release(db, scenario, user.actor))

    @app.get("/api/v1/releases/{release_id}")
    def release_detail(
        release_id: UUID, user: Principal = Depends(principal), db: Session = Depends(transaction)
    ) -> ReleaseDetail:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        release = authorized_release(db, release_id, user, "read")
        observations = [
            ObservationView.model_validate(item)
            for item in db.scalars(
                select(Observation)
                .where(Observation.release_id == release_id)
                .order_by(Observation.created_at.desc(), Observation.id.desc())
                .limit(30)
            )
        ]
        action = db.scalar(
            select(Action)
            .where(Action.release_id == release_id)
            .order_by(Action.created_at.desc(), Action.id.desc())
            .limit(1)
        )
        events = db.scalars(
            select(Event).where(Event.release_id == release_id).order_by(Event.id.desc()).limit(80)
        )
        current_target = targets.get((release.environment, release.service))
        return ReleaseDetail(
            **ReleaseItem.model_validate(release).model_dump(),
            observe_only=bool(
                (release.target or {}).get("observe_only")
                or (release.target and current_target and current_target.observe_only)
            ),
            policy=release.policy,
            observation=observations[0] if observations else None,
            observations=observations,
            action=ActionView.model_validate(action) if action else None,
            events=[EventView.model_validate(event) for event in events],
        )

    @app.post("/api/v1/releases/{release_id}/observations/{observation_id}/policy-preview")
    def observation_preview(
        release_id: UUID,
        observation_id: UUID,
        thresholds: Thresholds,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ) -> PolicyPreview:
        release = authorized_release(db, release_id, user, "read")
        observation = db.get(Observation, observation_id)
        if observation is None or observation.release_id != release.id:
            raise Missing("找不到该发布的指标快照。")
        return preview_policy(Policy.model_validate(release.policy), observation, thresholds)

    @app.get("/api/v1/releases/{release_id}/observations/{observation_id}/citation")
    def citation(
        release_id: UUID,
        observation_id: UUID,
        reference: str = Query(max_length=180),
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ) -> Response:
        release = authorized_release(db, release_id, user, "read")
        observation = db.get(Observation, observation_id)
        match = re.fullmatch(r"incident:([\w-]+)@([\w.-]+)#L(\d+)-L(\d+)", reference)
        if not memory or not match or not observation or observation.release_id != release_id:
            raise Missing("找不到此历史引用。")
        findings = (observation.investigation or {}).get("findings", [])
        if not any(
            item["reference"] == reference for finding in findings for item in finding["citations"]
        ):
            raise Missing("找不到此历史引用。")
        markdown = memory.get(match[1], match[2], f"{release.environment}/{release.service}")
        if markdown is None:
            raise Missing("找不到此历史原文。")
        return Response(markdown, media_type="text/plain")

    def incident_release(db: Session, release_id: UUID, user: Principal, permission: str):
        release = authorized_release(db, release_id, user, permission)
        if reviews is None:
            raise Missing("未配置事故记忆库。")
        if release.status not in {
            ReleaseStatus.PROMOTED,
            ReleaseStatus.ABORTED,
            ReleaseStatus.SUPERSEDED,
        }:
            raise Conflict("发布结束后可以提交事故记录。")
        return release

    @app.get("/api/v1/releases/{release_id}/incident")
    def incident(
        release_id: UUID, user: Principal = Depends(principal), db: Session = Depends(transaction)
    ):
        incident_release(db, release_id, user, "read")
        return reviews.latest(release_id)

    @app.post("/api/v1/releases/{release_id}/incident", status_code=201)
    def submit_incident(
        release_id: UUID,
        draft: IncidentDraft,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ):
        incident_release(db, release_id, user, "operate")
        return reviews.submit(release_id, draft, user.actor)

    @app.post("/api/v1/releases/{release_id}/incident/{revision}/publish")
    def publish_incident(
        release_id: UUID,
        revision: int,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ):
        release = incident_release(db, release_id, user, "review")
        return reviews.publish(release, revision, user.actor)

    @app.post("/api/v1/releases/{release_id}/actions/{action_id}/decision")
    def decision(
        release_id: UUID,
        action_id: UUID,
        payload: ApprovalRequest,
        user: Principal = Depends(principal),
        db: Session = Depends(transaction),
    ) -> ActionView:
        with db.begin():
            authorized_release(db, release_id, user, "approve")
            action = decide_action(
                db,
                release_id,
                action_id,
                payload.observation_id,
                payload.decision,
                user.actor,
                payload.note.strip(),
                check_target,
                payload.evidence_version,
            )
            return ActionView.model_validate(action)

    @app.post("/api/v1/releases/{release_id}/reassess")
    def sample(
        release_id: UUID, user: Principal = Depends(principal), db: Session = Depends(transaction)
    ) -> ReleaseItem:
        with db.begin():
            authorized_release(db, release_id, user, "operate")
            return ReleaseItem.model_validate(reassess(db, release_id, user.actor))

    @app.get("/api/v1/audit")
    def audit(
        user: Principal = Depends(principal), db: Session = Depends(transaction)
    ) -> list[AuditEntry]:
        records = db.execute(
            user.filter_releases(
                select(Event, Release.service).join(Release).order_by(Event.id.desc()).limit(80)
            )
        )
        return [
            AuditEntry(**EventView.model_validate(event).model_dump(), service=service)
            for event, service in records
        ]

    return app


app = create_app()
