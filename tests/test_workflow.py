import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from preflight.api import create_app
from preflight.domain import JobKind, ReleaseStatus
from preflight.jobs import Worker
from preflight.models import Job, ReplayReceipt, ReplayRollout
from preflight.releases import create_release
from preflight.scenarios import SCENARIOS


@pytest.fixture
def client(sessions):
    with TestClient(create_app(sessions)) as running:
        yield running


def drain(worker):
    for _ in range(20):
        if not worker.run_once():
            return
    pytest.fail("Task queue did not settle")


def details(client, scenario):
    releases = client.get("/api/v1/releases").json()
    release_id = next(row["id"] for row in releases if row["scenario"] == scenario)
    return client.get("/api/v1/releases/" + release_id).json()


def decide(client, release, decision="approve", observation_id=None, note="reviewed"):
    return client.post(
        f"/api/v1/releases/{release['id']}/actions/{release['action']['id']}/decision",
        json={
            "decision": decision,
            "observation_id": observation_id or release["observation"]["id"],
            "note": note,
        },
    )


def expire(sessions, job_id):
    with sessions.begin() as db:
        db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_until=func.clock_timestamp() - timedelta(seconds=1))
        )


def test_all_three_replays_follow_observed_policy(client, sessions):
    drain(Worker(sessions, 15))
    healthy = details(client, "catalog-healthy")
    assert healthy["status"] == "promoted"
    assert healthy["weight"] == 100
    assert [
        event["details"]["weight"]
        for event in healthy["events"]
        if event["kind"] == "action_confirmed"
    ] == [100, 50]
    sparse = details(client, "inventory-low-traffic")
    assert sparse["status"] == "paused"
    assert sparse["observation"]["telemetry"]["canary"]["requests"] < 200
    assert sparse["action"] is None
    regression = details(client, "checkout-regression")
    assert regression["status"] == "approval"
    assert regression["observation"]["checks"]
    assert regression["action"]["observation_id"] == regression["observation"]["id"]


def test_policy_preview_reuses_snapshot_without_changing_approval(client, sessions):
    drain(Worker(sessions, 15))
    release = details(client, "checkout-regression")
    observation = release["observation"]
    path = f"/api/v1/releases/{release['id']}/observations/{observation['id']}/policy-preview"
    thresholds = {
        "minimum_requests": 1,
        "max_error_rate": 100,
        "max_error_delta": 100,
        "max_latency_ratio": 100,
    }
    result = client.post(path, json=thresholds)
    assert result.status_code == 200
    assert result.json()["recorded_outcome"] == "regression"
    assert result.json()["candidate"]["outcome"] == "pass"
    assert client.post(path, json={**thresholds, "auto_promote": True}).status_code == 422
    other = details(client, "inventory-low-traffic")
    assert client.post(path.replace(release["id"], other["id"]), json=thresholds).status_code == 404
    assert details(client, "checkout-regression") == release


def test_approval_is_idempotent_under_concurrency(client, sessions):
    drain(Worker(sessions, 15))
    regression = details(client, "checkout-regression")
    assert decide(client, regression, observation_id=str(uuid4())).status_code == 409
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: decide(client, regression), range(4)))
    assert {response.status_code for response in responses} == {200}
    assert decide(client, regression, decision="reject").status_code == 409
    with sessions() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.action_id == UUID(regression["action"]["id"]))
            )
            == 1
        )


def test_takeover_after_effect_reconciles_and_ignores_old_lease(client, sessions):
    first = Worker(sessions, 15)
    drain(first)
    regression = details(client, "checkout-regression")
    assert decide(client, regression).status_code == 200
    claim = first.claim()
    assert claim is not None and claim.kind == JobKind.EXECUTE
    prepared = first.prepare_execution(claim)
    assert prepared is not None
    command, allowed = prepared
    assert allowed
    effect = first.publisher.apply(command)

    expire(sessions, claim.id)
    second = Worker(sessions, 15)
    new_claim = second.claim()
    assert new_claim is not None and new_claim.id == claim.id and new_claim.token != claim.token
    first.confirm(claim, effect)
    assert details(client, "checkout-regression")["status"] == "executing"
    second.process(new_claim)

    completed = details(client, "checkout-regression")
    assert completed["status"] == "aborted" and completed["weight"] == 0
    assert sum(event["kind"] == "action_confirmed" for event in completed["events"]) == 1
    with sessions() as db:
        assert db.get_one(ReplayRollout, command.release_id).generation == 1
        assert db.get_one(ReplayReceipt, command.id).weight == 0


def test_takeover_after_lost_confirmation_promotes_only_one_stage(sessions):
    with sessions.begin() as db:
        release_id = create_release(db, SCENARIOS["catalog-healthy"]).id
    first = Worker(sessions, 15)
    assert first.run_once()
    interrupted = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os

from preflight.database import connect
from preflight.domain import JobKind
from preflight.jobs import Worker

worker = Worker(connect(os.environ['PREFLIGHT_TEST_DATABASE_URL']), 15)
claim = worker.claim()
assert claim is not None and claim.kind == JobKind.EXECUTE
command, allowed = worker.prepare_execution(claim)
assert allowed and worker.publisher.apply(command).weight == 50
os._exit(73)
""",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert interrupted.returncode == 73, interrupted.stderr
    with sessions() as db:
        job_id = db.scalar(
            select(Job.id).where(Job.release_id == release_id, Job.kind == JobKind.EXECUTE)
        )
        assert db.get_one(ReplayRollout, release_id).weight == 50
    expire(sessions, job_id)
    assert Worker(sessions, 15).run_once()
    with sessions() as db:
        assert db.get_one(ReplayRollout, release_id).weight == 50
        assert db.get_one(ReplayRollout, release_id).generation == 1


def test_stale_external_revision_prevents_execution(client, sessions):
    drain(Worker(sessions, 15))
    regression = details(client, "checkout-regression")
    assert decide(client, regression).status_code == 200
    with sessions.begin() as db:
        db.get_one(ReplayRollout, UUID(regression["id"])).revision = "new-sha"
    drain(Worker(sessions, 15))
    release = details(client, "checkout-regression")
    assert release["status"] == ReleaseStatus.NEEDS_REVIEW
    assert release["weight"] == 10


def test_rejection_preserves_weight_and_resampling_versions_evidence(client, sessions):
    worker = Worker(sessions, 15)
    drain(worker)
    regression = details(client, "checkout-regression")
    assert decide(client, regression, decision="reject").status_code == 200
    paused = details(client, "checkout-regression")
    assert paused["status"] == "paused" and paused["weight"] == 10
    assert client.post(f"/api/v1/releases/{paused['id']}/reassess").status_code == 200
    drain(worker)
    updated = details(client, "checkout-regression")
    assert updated["status"] == "approval"
    assert updated["observation"]["id"] != regression["observation"]["id"]
    assert updated["action"]["id"] != regression["action"]["id"]
