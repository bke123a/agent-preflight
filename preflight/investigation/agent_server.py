import logging
import os
from functools import partial
from typing import cast

import uvicorn

from preflight.config import Settings
from preflight.database import connect
from preflight.investigation.a2a import TITLES, create_agent
from preflight.investigation.contracts import AgentRole
from preflight.investigation.memory import IncidentMemory
from preflight.investigation.specialists import investigate
from preflight.investigation.tracing import configure_tracing
from preflight.live.telemetry import Prometheus


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    role = cast(AgentRole, os.environ["PREFLIGHT_AGENT_ROLE"])
    if role not in TITLES:
        raise ValueError(f"Unknown agent role: {role}")
    configure_tracing(f"preflight-{role}")
    memory = None
    prometheus = None
    if role == "history":
        memory = IncidentMemory(connect(os.environ["PREFLIGHT_KNOWLEDGE_URL"]))
        memory.setup()
    if role == "telemetry":
        settings = Settings()
        prometheus = Prometheus(settings.prometheus_url, min(2.0, settings.cluster_timeout_seconds))
    app = create_agent(
        role,
        os.environ["PREFLIGHT_AGENT_URL"],
        partial(investigate, role, memory=memory, prometheus=prometheus),
    )
    try:
        uvicorn.run(app, host="0.0.0.0", port=8000)
    finally:
        if prometheus:
            prometheus.close()


if __name__ == "__main__":
    main()
