import asyncio
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy.engine import make_url

from preflight.investigation.a2a import AgentClient, create_agent
from preflight.investigation.contracts import (
    Citation,
    ErrorCheck,
    Finding,
    InvestigationRequest,
    MetricsScope,
)
from preflight.investigation.graph import InvestigationFlow
from preflight.investigation.specialists import investigate, telemetry


def request_for_release():
    return InvestigationRequest(
        release_id=uuid4(),
        observation_id=uuid4(),
        service="checkout-api",
        stable_revision="old",
        canary_revision="new",
        telemetry={
            "stable": {"requests": 500, "error_rate": 0, "p95_ms": 50},
            "canary": {"requests": 60, "error_rate": 35, "p95_ms": 35},
            "points": [{"stable": 0, "canary": rate} for rate in (30, 35, 40)],
        },
        changes=[],
    )


def test_a2a_exposes_a_card_and_returns_a_completed_task(monkeypatch):
    url = "http://agent:8000"
    app = create_agent("telemetry", url, telemetry)
    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.ASGITransport(app=app), **kwargs),
    )

    async def run():
        async with app.router.lifespan_context(app):
            consumer = AgentClient({"telemetry": url})
            result = await consumer.send("telemetry", request_for_release())
            assert result.state == "done"
            assert result.task_id
            assert result.signals == ["canary_errors"]

    asyncio.run(run())


def test_check_cohorts_uses_only_intervals_with_both_versions():
    request = request_for_release()
    request.task = "check_cohorts"
    request.telemetry["points"].append({"stable": None, "canary": 20})
    assert "3 个可比采样点" in telemetry(request).summary


def test_graph_recovers_with_postgres_checkpoint(database):
    url = make_url(os.environ["PREFLIGHT_TEST_DATABASE_URL"]).set(drivername="postgresql")
    dsn = url.render_as_string(hide_password=False)
    calls = Counter()

    class Agent:
        async def send(self, role, request):
            calls[role] += 1
            if role == "history" and calls[role] == 1:
                raise RuntimeError("Interrupted after first evidence batch")
            if role == "history":
                assert request.signals == ["canary_errors"]
                return Finding(
                    role=role,
                    state="done",
                    summary="Prior timeout",
                    citations=[Citation(title="Timeout", reference="incident:1", excerpt="Test")],
                )
            if role == "telemetry":
                return telemetry(request)
            return Finding(role=role, state="done", summary="Observed change")

    request = request_for_release()
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()
        flow = InvestigationFlow(Agent(), saver)
        with pytest.raises(RuntimeError, match="Interrupted"):
            flow.run(request)

    with PostgresSaver.from_conn_string(dsn) as saver:
        flow = InvestigationFlow(Agent(), saver)
        result = flow.run(request)
        assert result.verification is not None
        assert "3 个可比采样点" in result.verification.summary
        assert flow.run(request) == result
        assert calls == {"telemetry": 2, "changes": 1, "history": 2}


@pytest.mark.parametrize(
    ("reason", "include_canary", "expected"),
    [
        ("reservation_temporarily_unavailable", True, "supports"),
        ("other_error", True, "not_supported"),
        ("reservation_temporarily_unavailable", False, "missing"),
    ],
)
def test_model_hypothesis_uses_one_scoped_a2a_query(monkeypatch, reason, include_canary, expected):
    request = request_for_release()
    request.service = "inventory-api"
    end = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    request.metrics_scope = MetricsScope(
        namespace="inventory",
        job="inventory",
        metric="inventory_requests_total",
        start=end - timedelta(seconds=45),
        end=end,
    )
    check = ErrorCheck(
        tool="compare_error_outcomes",
        status_code=503,
        error_reason="reservation_temporarily_unavailable",
    )
    calls = []

    def sample(revision, code, reason, count):
        return {
            "metric": {"rollout_hash": revision, "status_code": code, "error_reason": reason},
            "value": [end.timestamp(), str(count)],
        }

    class Metrics:
        def request(self, method, *, query, time):
            assert method == "query" and time == end.timestamp()
            assert 'job="inventory",namespace="inventory",rollout_hash=~"old|new"' in query
            assert "[45s]" in query
            assert check.error_reason not in query
            calls.append(query)
            rows = [sample("old", "200", "none", 500)]
            if include_canary:
                rows.extend([sample("new", "200", "none", 39), sample("new", "503", reason, 21)])
            return rows

    class Model:
        def enrich(self, result, findings, diff):
            result.model_status = "generated"
            result.model_tool_request = check

    url = "http://agent:8000"
    app = create_agent(
        "telemetry", url, lambda item: investigate("telemetry", item, prometheus=Metrics())
    )
    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.ASGITransport(app=app), **kwargs),
    )
    client = AgentClient({"telemetry": url})

    class Agents:
        async def send(self, role, item):
            if role == "telemetry":
                return await client.send(role, item)
            return Finding(role=role, state="done", summary="Evidence")

    graph = InvestigationFlow(Agents(), InMemorySaver(), Model())
    result = graph.run(request)
    assert result.tool_result.status == expected
    assert result.tool_result.task_id
    assert result.tool_result.scope == request.metrics_scope
    assert graph.run(request) == result
    assert len(calls) == 1
