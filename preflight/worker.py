import logging
import signal
from contextlib import ExitStack
from math import ceil
from threading import Event
from time import monotonic, sleep

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import OperationalError
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from preflight.config import Settings
from preflight.database import connect
from preflight.investigation.a2a import AgentClient
from preflight.investigation.graph import InvestigationFlow
from preflight.investigation.synthesis import Synthesizer
from preflight.investigation.tracing import configure_tracing
from preflight.jobs import Worker
from preflight.live.discovery import safe_sync
from preflight.live.github import GitHub
from preflight.live.kube import Kubernetes
from preflight.live.targets import Rollouts, configured_targets
from preflight.live.telemetry import Prometheus

logger = logging.getLogger(__name__)


def setup_checkpoints(dsn: str) -> None:
    # A waiter closes its transaction before sleeping so migration DDL can complete.
    while True:
        try:
            with PostgresSaver.from_conn_string(dsn) as store:
                cursor = store.conn.execute("SELECT pg_try_advisory_lock(43290719) AS acquired")
                if cursor.fetchone()["acquired"]:
                    store.setup()
                    return
        except OperationalError as error:
            logger.warning("Checkpoint database is unavailable: %s", type(error).__name__)
        sleep(1)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    sessions = connect(settings.database_url)
    kube = prometheus = rollouts = github = None
    targets = {}
    resources = ExitStack()
    investigation = None
    investigation_lease_seconds = None
    if settings.kubernetes_enabled:
        github = GitHub(settings.github_token.get_secret_value(), settings.github_timeout_seconds)
        resources.callback(github.close)
    configure_tracing("preflight-worker")
    if settings.investigations_enabled:
        synthesizer = None
        endpoint = settings.model_endpoint()
        if endpoint:
            synthesizer = Synthesizer(
                endpoint,
                settings.model_name.strip(),
                settings.model_token.get_secret_value(),
                settings.model_timeout_seconds,
            )
            resources.callback(synthesizer.close)
            # The graph has up to four sequential A2A stages including model verification.
            investigation_lease_seconds = ceil(
                16 + settings.github_timeout_seconds + settings.model_timeout_seconds + 10
            )
        url = make_url(settings.database_url).set(drivername="postgresql")
        dsn = url.render_as_string(hide_password=False)
        setup_checkpoints(dsn)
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
            synthesizer,
            github,
        )
    if settings.kubernetes_enabled:
        kube = Kubernetes(
            settings.kubernetes_url,
            settings.kubernetes_credentials,
            settings.cluster_timeout_seconds,
        )
        targets = configured_targets(settings)
        rollouts = Rollouts.connect(kube, targets)
        prometheus = Prometheus(settings.prometheus_url, settings.cluster_timeout_seconds)
    worker = Worker(
        sessions,
        settings.job_lease_seconds,
        rollouts,
        prometheus,
        settings.sample_seconds,
        github,
        investigation,
        investigation_lease_seconds,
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
                if rollouts and monotonic() >= next_sync:
                    for key, argo in rollouts.clients.items():
                        safe_sync(sessions, argo, settings.sample_seconds, targets[key].policy)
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
        resources.close()


if __name__ == "__main__":
    main()
