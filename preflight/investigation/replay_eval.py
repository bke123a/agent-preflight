"""Replay one inventory hypothesis against labeled observations through the production graph."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver

from preflight.investigation.contracts import (
    ErrorCheck,
    Finding,
    InvestigationRequest,
    MetricsScope,
)
from preflight.investigation.graph import InvestigationFlow
from preflight.investigation.specialists import investigate
from preflight.live.kube import DependencyUnavailable

REASON = "reservation_temporarily_unavailable"


@dataclass(frozen=True)
class Scenario:
    name: str
    expected: str
    grouped_reason: str = REASON
    include_canary: bool = True
    grouped_errors: int = 48
    unavailable: bool = False


SCENARIOS = (
    Scenario("target_error_increased", "supports"),
    Scenario("same_error_rate_different_reason", "not_supported", grouped_reason="upstream_error"),
    Scenario("missing_canary_series", "missing", include_canary=False),
    Scenario("grouping_disagrees_with_snapshot", "missing", grouped_errors=0),
    Scenario("prometheus_unavailable", "unavailable", unavailable=True),
)


class RecordedPrometheus:
    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.calls = 0

    def request(self, endpoint: str, *, query: str, time: float) -> list[dict]:
        self.calls += 1
        if self.scenario.unavailable:
            raise DependencyUnavailable("Recorded Prometheus outage")
        cohorts = [("stable", "200", "none", 96)]
        if self.scenario.include_canary:
            errors = self.scenario.grouped_errors
            cohorts.extend(
                [
                    ("canary", "200", "none", 96 - errors),
                    ("canary", "503", self.scenario.grouped_reason, errors),
                ]
            )
        return [
            {
                "metric": {"rollout_hash": revision, "status_code": code, "error_reason": reason},
                "value": [time, str(count)],
            }
            for revision, code, reason, count in cohorts
        ]


class ReplayAgents:
    def __init__(self, prometheus: RecordedPrometheus) -> None:
        self.prometheus = prometheus

    async def send(self, role, request) -> Finding:
        if role == "history":
            return Finding(
                role=role, state="done", summary="No incident references in this replay."
            )
        return investigate(role, request, prometheus=self.prometheus)


class RecordedHypothesis:
    def enrich(self, result, findings, diffs) -> None:
        result.model_status = "generated"
        result.synthesis = "The low-stock branch may raise the rate of the target 503."
        result.model_tool_request = ErrorCheck(
            tool="compare_error_outcomes", status_code=503, error_reason=REASON
        )


def evaluate() -> dict:
    end = datetime(2026, 12, 1, 10, tzinfo=UTC)
    cases = []
    for scenario in SCENARIOS:
        prometheus = RecordedPrometheus(scenario)
        flow = InvestigationFlow(ReplayAgents(prometheus), InMemorySaver(), RecordedHypothesis())
        request = InvestigationRequest(
            release_id=uuid4(),
            observation_id=uuid4(),
            service="inventory-api",
            stable_revision="stable",
            canary_revision="canary",
            telemetry={
                "stable": {"requests": 96, "errors": 0, "error_rate": 0, "p95_ms": 10},
                "canary": {"requests": 96, "errors": 48, "error_rate": 50, "p95_ms": 10},
            },
            changes=[],
            metrics_scope=MetricsScope(
                namespace="inventory",
                job="inventory",
                metric="inventory_requests_total",
                start=end - timedelta(seconds=45),
                end=end,
            ),
        )
        result = flow.run(request)
        observation = result.tool_result
        actual = observation.status if observation else None
        reused = flow.run(request) == result
        cases.append(
            {
                "case": scenario.name,
                "expected": scenario.expected,
                "actual": actual,
                "prometheus_calls": prometheus.calls,
                "checkpoint_reused": reused,
                "passed": actual == scenario.expected and reused and prometheus.calls == 1,
            }
        )
    return {"passed": sum(case["passed"] for case in cases), "total": len(cases), "cases": cases}


def main() -> None:
    report = evaluate()
    print(json.dumps(report, indent=2))
    if report["passed"] != report["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
