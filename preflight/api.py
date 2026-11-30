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
from preflight.models import Action, Event, Release
from preflight.releases import (
    Conflict,
    Missing,
    bootstrap,
    create_release,
    decide_action,
    latest_observation,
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
    database = sessions if sessions is not None else connect(Settings().database_url)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        with database.begin() as db:
            bootstrap(db)
        yield

    app = FastAPI(title="Agent Preflight", version="0.1.0", lifespan=lifespan)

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

    @app.get("/api/health")
    def ready(db: Session = Depends(transaction)) -> dict[str, str]:
        db.execute(text("SELECT 1"))
        return {"status": "ready", "mode": "replay"}

    @app.get("/api/v1/scenarios")
    def scenarios() -> list[ScenarioView]:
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
        observation = latest_observation(db, release_id)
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
            observation=ObservationView.model_validate(observation) if observation else None,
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
