from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from preflight.config import Settings
from preflight.database import connect
from preflight.domain import ReleaseStatus
from preflight.live.discovery import configured_target
from preflight.live.kube import DependencyUnavailable, Kubernetes, TargetMissing
from preflight.live.rollout import Argo
from preflight.models import Action, Event, Observation, Release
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
)


def create_app(sessions: sessionmaker[Session] | None = None) -> FastAPI:
    settings = Settings()
    database = sessions if sessions is not None else connect(settings.database_url)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if settings.replay_enabled:
            with database.begin() as db:
                bootstrap(db)
        kube = None
        if settings.kubernetes_enabled:
            kube = Kubernetes(
                settings.kubernetes_url,
                settings.kubernetes_credentials,
                settings.cluster_timeout_seconds,
            )
            _app.state.argo = Argo(kube, configured_target(settings))
        try:
            yield
        finally:
            if kube:
                kube.close()

    app = FastAPI(title="Agent Preflight", version="0.3.0", lifespan=lifespan)

    def check_target(release: Release, action: Action) -> None:
        argo = getattr(app.state, "argo", None)
        if argo is None:
            raise DependencyUnavailable("集群连接未配置。")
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

    @app.get("/api/v1/scenarios")
    def scenarios() -> list[ScenarioView]:
        if not settings.replay_enabled:
            return []
        return [
            ScenarioView(
                key=item.key, service=item.service, title=item.title, description=item.description
            )
            for item in SCENARIOS.values()
        ]

    @app.get("/api/v1/releases")
    def releases(
        status: ReleaseStatus | None = None,
        limit: int = Query(default=50, ge=1, le=100),
        db: Session = Depends(transaction),
    ) -> list[ReleaseItem]:
        query = select(Release).order_by(Release.created_at.desc(), Release.id.desc()).limit(limit)
        if status:
            query = query.where(Release.status == status)
        return [ReleaseItem.model_validate(item) for item in db.scalars(query)]

    @app.post("/api/v1/releases", status_code=201)
    def replay(payload: ReplayRequest, db: Session = Depends(transaction)) -> ReleaseItem:
        if not settings.replay_enabled:
            raise Missing("此环境使用 Kubernetes 发布。")
        scenario = SCENARIOS.get(payload.scenario)
        if scenario is None:
            raise Missing("找不到该发布案例。")
        with db.begin():
            return ReleaseItem.model_validate(create_release(db, scenario))

    @app.get("/api/v1/releases/{release_id}")
    def release_detail(release_id: UUID, db: Session = Depends(transaction)) -> ReleaseDetail:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        release = db.get(Release, release_id)
        if release is None:
            raise Missing("找不到这条发布记录。")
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
        return ReleaseDetail(
            **ReleaseItem.model_validate(release).model_dump(),
            policy=release.policy,
            observation=observations[0] if observations else None,
            observations=observations,
            action=ActionView.model_validate(action) if action else None,
            events=[EventView.model_validate(event) for event in events],
        )

    @app.post("/api/v1/releases/{release_id}/actions/{action_id}/decision")
    def decision(
        release_id: UUID,
        action_id: UUID,
        payload: ApprovalRequest,
        db: Session = Depends(transaction),
    ) -> ActionView:
        with db.begin():
            action = decide_action(
                db,
                release_id,
                action_id,
                payload.observation_id,
                payload.decision,
                "release-owner",
                payload.note.strip(),
                check_target,
            )
            return ActionView.model_validate(action)

    @app.post("/api/v1/releases/{release_id}/reassess")
    def sample(release_id: UUID, db: Session = Depends(transaction)) -> ReleaseItem:
        with db.begin():
            return ReleaseItem.model_validate(reassess(db, release_id))

    @app.get("/api/v1/audit")
    def audit(db: Session = Depends(transaction)) -> list[AuditEntry]:
        records = db.execute(
            select(Event, Release.service).join(Release).order_by(Event.id.desc()).limit(80)
        )
        return [
            AuditEntry(**EventView.model_validate(event).model_dump(), service=service)
            for event, service in records
        ]

    return app


app = create_app()
