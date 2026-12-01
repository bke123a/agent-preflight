import logging
import signal
from threading import Event
from time import monotonic

from sqlalchemy.exc import SQLAlchemyError

from preflight.config import Settings
from preflight.database import connect
from preflight.jobs import Worker
from preflight.live.discovery import configured_target, safe_sync
from preflight.live.kube import Kubernetes
from preflight.live.rollout import Argo
from preflight.live.telemetry import Prometheus

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    sessions = connect(settings.database_url)
    kube = prometheus = argo = None
    if settings.kubernetes_enabled:
        kube = Kubernetes(
            settings.kubernetes_url,
            settings.kubernetes_credentials,
            settings.cluster_timeout_seconds,
        )
        argo = Argo(kube, configured_target(settings))
        prometheus = Prometheus(settings.prometheus_url, settings.cluster_timeout_seconds)
    worker = Worker(sessions, settings.job_lease_seconds, argo, prometheus, settings.sample_seconds)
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


if __name__ == "__main__":
    main()
