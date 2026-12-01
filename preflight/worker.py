import logging
import signal
from contextlib import ExitStack
from threading import Event
from time import monotonic

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from preflight.config import Settings
from preflight.database import connect
from preflight.investigation.a2a import AgentClient
from preflight.investigation.graph import InvestigationFlow
from preflight.investigation.tracing import configure_tracing
from preflight.jobs import Worker
from preflight.live.discovery import configured_target, safe_sync
from preflight.live.github import GitHub
from preflight.live.kube import Kubernetes
from preflight.live.rollout import Argo
from preflight.live.telemetry import Prometheus

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    sessions = connect(settings.database_url)
    kube = prometheus = argo = github = None
    resources = ExitStack()
    investigation = None
    if settings.investigations_enabled:
        configure_tracing("preflight-worker")
        url = make_url(settings.database_url).set(drivername="postgresql")
        dsn = url.render_as_string(hide_password=False)
        with PostgresSaver.from_conn_string(dsn) as setup:
            setup.conn.execute("SELECT pg_advisory_lock(43290719)")
            setup.setup()
        pool = resources.enter_context(
            ConnectionPool(
                dsn,
                min_size=1,
                max_size=2,
                open=False,
                check=ConnectionPool.check_connection,
                kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            )
        )
        investigation = InvestigationFlow(
            AgentClient(
                {
                    "telemetry": settings.telemetry_agent_url,
                    "changes": settings.changes_agent_url,
                    "history": settings.history_agent_url,
                }
            ),
            PostgresSaver(pool),
        )
    if settings.kubernetes_enabled:
        kube = Kubernetes(
            settings.kubernetes_url,
            settings.kubernetes_credentials,
            settings.cluster_timeout_seconds,
        )
        argo = Argo(kube, configured_target(settings))
        prometheus = Prometheus(settings.prometheus_url, settings.cluster_timeout_seconds)
        github = GitHub(settings.github_token.get_secret_value(), settings.github_timeout_seconds)
    worker = Worker(
        sessions,
        settings.job_lease_seconds,
        argo,
        prometheus,
        settings.sample_seconds,
        github,
        investigation,
    )
    stopping = Event()

    def shutdown(_signal: int, _frame: object) -> None:
        stopping.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    logger.info("Release worker ready (kubernetes=%s)", settings.kubernetes_enabled)
    next_sync = 0.0
    try:
        while not stopping.is_set():
            try:
                if argo and monotonic() >= next_sync:
                    safe_sync(sessions, argo, settings.sample_seconds)
                    next_sync = monotonic() + settings.discovery_interval_seconds
                if worker.run_once():
                    continue
            except SQLAlchemyError:
                logger.exception("Worker database operation failed; polling will retry")
            stopping.wait(settings.worker_poll_seconds)
    finally:
        if kube:
            kube.close()
        if prometheus:
            prometheus.close()
        if github:
            github.close()
        resources.close()


if __name__ == "__main__":
    main()
