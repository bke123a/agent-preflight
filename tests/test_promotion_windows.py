from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from preflight.domain import Cohort, JobKind, JobStatus, Policy, ReleaseStatus
from preflight.jobs import Worker
from preflight.live.telemetry import Assessment, snapshot
from preflight.models import Action, Job, Observation, Release
from preflight.releases import enqueue


def test_overlapping_windows_cannot_release_traffic(sessions, monkeypatch):
    start = datetime(2026, 12, 7, 10, tzinfo=UTC)
    policy = Policy(window_minutes=1, minimum_requests=1, consecutive_passes=2)
    with sessions.begin() as db:
        release = Release(
            source="kubernetes",
            target={"paused_at": start.isoformat()},
            scenario="live",
            service="demo",
            environment="demo",
            stable_revision="old",
            canary_revision="new",
            status=ReleaseStatus.ANALYZING,
            weight=10,
            generation=1,
            policy=policy.model_dump(),
        )
        db.add(release)
        db.flush()
        release_id = release.id
        enqueue(db, release, JobKind.ASSESS)

    worker = Worker(sessions, 15)
    healthy = Cohort(requests=100, errors=0, p95_ms=50)
    offsets = iter([0, 15, 60])

    def sample(_claim):
        beginning = start + timedelta(seconds=next(offsets))
        telemetry = snapshot(
            healthy,
            healthy,
            window_start=beginning.isoformat(),
            window_end=(beginning + timedelta(minutes=1)).isoformat(),
        )
        return Assessment(healthy, healthy, telemetry, [])

    monkeypatch.setattr(worker, "observe", sample)
    for expected_actions in [0, 0, 1]:
        assert worker.run_once()
        with sessions.begin() as db:
            assert db.scalar(select(func.count(Action.id))) == expected_actions
            db.execute(
                update(Job)
                .where(Job.kind == JobKind.ASSESS, Job.status == JobStatus.QUEUED)
                .values(available_at=func.clock_timestamp())
            )
    with sessions() as db:
        assert db.get_one(Release, release_id).status == ReleaseStatus.EXECUTING
        rows = list(db.scalars(select(Observation).order_by(Observation.created_at)))
        progress = [item.telemetry["promotion_progress"] for item in rows]
        assert [item["passed"] for item in progress] == [1, 1, 2]
        assert progress[-1]["observations"] == [str(rows[0].id), str(rows[-1].id)]
