"""Exercise approval and worker recovery with synchronous PostgreSQL replication."""

import subprocess
from time import monotonic, sleep
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from preflight.api import create_app
from preflight.database import connect
from preflight.domain import JobKind
from preflight.jobs import Worker

IMAGE = "postgres:17-alpine"
DATABASE = "preflight_failover_test"


def docker(*args, check=True):
    return subprocess.run(
        ("docker", *args), check=check, capture_output=True, text=True, timeout=60
    ).stdout.strip()


def sql(container, statement):
    return docker("exec", container, "psql", "-U", "preflight", "-d", DATABASE, "-Atc", statement)


def wait_for(check, description):
    deadline = monotonic() + 45
    while monotonic() < deadline:
        try:
            if check():
                return
        except subprocess.CalledProcessError:
            pass
        sleep(0.5)
    raise RuntimeError(f"Timed out waiting for {description}")


def exercise(sessions, primary, standby):
    with TestClient(create_app(sessions)) as client:
        release = next(
            row
            for row in client.get("/api/v1/releases").json()
            if row["scenario"] == "checkout-regression"
        )
        path = f"/api/v1/releases/{release['id']}"
        worker = Worker(sessions, 3)
        while worker.run_once():
            pass
        detail = client.get(path).json()
        action = detail["action"]["id"]
        decision = f"{path}/actions/{action}/decision"
        payload = {
            "decision": "approve",
            "observation_id": detail["observation"]["id"],
            "note": "PostgreSQL failover exercise",
        }
        assert client.post(decision, json=payload).status_code == 200
        claim = worker.claim()
        assert claim is not None and claim.kind == JobKind.EXECUTE
        prepared = worker.prepare_execution(claim)
        assert prepared is not None
        operation, allowed = prepared
        assert allowed and worker.publisher.apply(operation).weight == 0

        outage = monotonic()
        docker("kill", primary)
        assert client.post(decision, json=payload).status_code == 503
        assert sql(standby, "SELECT pg_promote(true, 20)") == "t"
        recovered = client.post(decision, json=payload)
        assert recovered.status_code == 200, recovered.text
        print(f"Database write path recovered after {monotonic() - outage:.2f}s", flush=True)

        def resumed():
            worker.run_once()
            return client.get(path).json()["status"] == "aborted"

        wait_for(resumed, "a worker to reconcile the persisted action receipt")
        result = client.get(path).json()
        assert result["weight"] == 0
        assert sum(event["kind"] == "action_confirmed" for event in result["events"]) == 1
        with sessions() as db:
            assert db.scalar(text("SELECT NOT pg_is_in_recovery()"))
            assert (
                db.scalar(
                    text("SELECT count(*) FROM jobs WHERE action_id = :action"), {"action": action}
                )
                == 1
            )
            assert (
                db.scalar(
                    text("SELECT count(*) FROM replay_receipts WHERE action_id = :action"),
                    {"action": action},
                )
                == 1
            )
        print("One approval, one execution job, one effect, one confirmation.", flush=True)


def main():
    network = f"preflight-failover-{uuid4().hex[:8]}"
    primary, standby = f"{network}-primary", f"{network}-standby"
    docker("network", "create", network)
    try:
        common = (
            "--network",
            network,
            "-p",
            "127.0.0.1::5432",
            "-e",
            "POSTGRES_USER=preflight",
            "-e",
            "POSTGRES_PASSWORD=preflight",
            "-e",
            f"POSTGRES_DB={DATABASE}",
        )
        docker("run", "-d", "--name", primary, *common, IMAGE)
        wait_for(lambda: sql(primary, "SELECT 1") == "1", "primary")
        docker(
            "exec",
            primary,
            "sh",
            "-ec",
            'echo "host replication preflight all scram-sha-256" >> "$PGDATA/pg_hba.conf"',
        )
        sql(primary, "SELECT pg_reload_conf()")
        docker(
            "run",
            "-d",
            "--name",
            standby,
            *common,
            "-e",
            f"PREFLIGHT_PRIMARY={primary}",
            "-e",
            "PGPASSWORD=preflight",
            IMAGE,
            "sh",
            "-ec",
            'pg_basebackup -h "$PREFLIGHT_PRIMARY" -U preflight -D "$PGDATA" -R -X stream; '
            "exec docker-entrypoint.sh postgres",
        )
        wait_for(
            lambda: sql(primary, "SELECT count(*) FROM pg_stat_replication WHERE state='streaming'")
            == "1",
            "streaming standby",
        )
        sql(primary, "ALTER SYSTEM SET synchronous_standby_names = '*'")
        sql(primary, "SELECT pg_reload_conf()")
        wait_for(
            lambda: sql(primary, "SELECT count(*) FROM pg_stat_replication WHERE sync_state='sync'")
            == "1",
            "synchronous replication",
        )
        hosts = [docker("port", node, "5432") for node in (primary, standby)]
        addresses = "&".join(f"host={host}" for host in hosts)
        url = (
            f"postgresql+psycopg://preflight:preflight@/{DATABASE}?"
            f"{addresses}&target_session_attrs=read-write"
        )
        config = Config("alembic.ini")
        config.attributes["database_url"] = url
        command.upgrade(config, "head")
        sessions = connect(url)
        try:
            exercise(sessions, primary, standby)
        finally:
            sessions.kw["bind"].dispose()
    finally:
        docker("rm", "-f", "-v", standby, primary, check=False)
        docker("network", "rm", network, check=False)


if __name__ == "__main__":
    main()
