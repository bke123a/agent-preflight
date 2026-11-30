import logging
import signal
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from preflight.config import Settings
from preflight.database import connect
from preflight.jobs import Worker

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    sessions = connect(settings.database_url)
    worker = Worker(sessions, settings.job_lease_seconds)
    stopping = Event()

    def shutdown(_signal: int, _frame: object) -> None:
        stopping.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    logger.info("Replay worker ready")
    while not stopping.is_set():
        try:
            if worker.run_once():
                continue
        except SQLAlchemyError:
            logger.exception("Worker database operation failed; polling will retry")
        stopping.wait(settings.worker_poll_seconds)


if __name__ == "__main__":
    main()
