from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from preflight.domain import ActionKind, Policy
from preflight.live.kube import DependencyUnavailable, PatchConflict
from preflight.live.rollout import Argo, Revision, ServiceTarget, Stage
from preflight.live.telemetry import Prometheus, collection_issue, revision_changes
from preflight.replay import Command, RolloutChanged


class FakeKubernetes:
    def __init__(self, conflict=False):
        self.patches = []
        self.conflict = conflict

    def update_status(self, resource, version, patch):
        self.patches.append((resource.name, version, patch))
        if self.conflict:
            raise PatchConflict(resource.path)


def live_command(kind):
    target = ServiceTarget(
        "checkout", "checkout-api", "checkout", "checkout-canary", "checkout-stable", "checkout", ""
    )
    stage = Stage(
        uid="test-rollout",
        spec_generation=4,
        version="920",
        step=1,
        weight=10,
        paused_at="2026-01-01T00:00:00Z",
        stable=Revision("stablehash", "checkout:v1", "", "150"),
        canary=Revision("canaryhash", "checkout:v2", "", "35"),
        aborted=False,
        complete=False,
        ready=True,
    )
    command = Command(uuid4(), uuid4(), kind, stage.canary.hash, 1, 10, stage.binding())
    return target, stage, command


def test_promotion_is_bound_to_resource_version_and_only_releases_one_pause(monkeypatch):
    target, stage, command = live_command(ActionKind.PROMOTE)
    kube = FakeKubernetes(conflict=True)
    argo = Argo(kube, target)
    monkeypatch.setattr(argo, "read", lambda: stage)
    assert argo.apply(command) is None
    assert kube.patches == [("checkout-api", "920", {"pauseConditions": None})]

    next_stage = replace(stage, step=3, weight=50, paused_at="2026-01-01T00:01:00Z")
    monkeypatch.setattr(argo, "read", lambda: next_stage)
    assert argo.receipt(command).weight == 50
    assert argo.apply(command).binding["paused_at"] == next_stage.paused_at
    assert len(kube.patches) == 1


def test_abort_waits_for_route_and_refuses_replaced_spec(monkeypatch):
    import pytest

    target, stage, command = live_command(ActionKind.ABORT)
    kube = FakeKubernetes()
    argo = Argo(kube, target)
    abort_pending = replace(stage, aborted=True, ready=False)
    monkeypatch.setattr(argo, "read", lambda: abort_pending)
    assert argo.apply(command) is None
    assert not kube.patches

    monkeypatch.setattr(argo, "read", lambda: replace(abort_pending, weight=0))
    assert argo.receipt(command).weight == 0

    monkeypatch.setattr(argo, "read", lambda: replace(stage, spec_generation=5))
    with pytest.raises(RolloutChanged):
        argo.apply(command)
    assert not kube.patches


def test_missing_error_series_is_not_interpreted_as_zero():
    totals = {"stable": 50, "canary": 40}
    errors = {"stable": 0}
    latency = {"stable": 0.1, "canary": 0.09}
    coverage = {"stable": 1, "canary": 1}
    assert collection_issue(set(totals), [totals, errors, latency, coverage])
    errors["canary"] = 0
    assert collection_issue(set(totals), [totals, errors, latency, coverage]) is None


def test_prometheus_unavailable_preserves_config_change_evidence(monkeypatch):
    target, stage, _command = live_command(ActionKind.ABORT)
    stage = replace(stage, paused_at=(datetime.now(UTC) - timedelta(seconds=37)).isoformat())
    binding = {**stage.binding(), "namespace": target.namespace, "repository": ""}

    def failed_query(*_args, **_kwargs):
        raise DependencyUnavailable("Prometheus unavailable")

    prometheus = Prometheus("http://localhost:9090", 0.1)
    monkeypatch.setattr(prometheus, "request", failed_query)
    try:
        result = prometheus.observe(binding, Policy())
        assert result.unavailable
        assert result.canary.requests == 0
        assert result.telemetry["points"] == []
    finally:
        prometheus.close()
    assert revision_changes(binding)[1]["path"] == "150 ms → 35 ms"


def test_observation_time_gate_avoids_sampling_early(monkeypatch):
    target, stage, _ = live_command(ActionKind.PROMOTE)
    stage = replace(stage, paused_at=(datetime.now(UTC) - timedelta(seconds=15)).isoformat())
    binding = {**stage.binding(), "namespace": target.namespace, "repository": ""}
    prometheus = Prometheus("http://localhost:9090", 0.1)

    def unexpected_query(*_args, **_kwargs):
        raise AssertionError("Prometheus should not be queried before the minimum observation time")

    monkeypatch.setattr(prometheus, "request", unexpected_query)
    try:
        result = prometheus.observe(binding, Policy(minimum_observation_seconds=45))
        assert "45 秒" in result.unavailable
    finally:
        prometheus.close()


@pytest.mark.parametrize("configured_read_only", [False, True])
def test_argo_rejects_write_when_target_or_release_is_read_only(configured_read_only):
    target, _, command = live_command(ActionKind.ABORT)
    kube = FakeKubernetes()
    argo = Argo(kube, replace(target, observe_only=configured_read_only))
    command = replace(
        command, binding={**command.binding, "observe_only": not configured_read_only}
    )
    with pytest.raises(RolloutChanged, match="只读"):
        argo.apply(command)
    assert not kube.patches


def test_scrape_coverage_requires_each_serving_pod_to_be_fresh(monkeypatch):
    target = {
        "stable": {"hash": "old"},
        "canary": {"hash": "new"},
        "scrape_max_age_seconds": 30,
    }
    pods = {"stable": {"old-1", "old-2"}, "canary": {"new-1"}}
    series = [
        {"metric": {"rollout_hash": revision, "pod": pod}, "value": [1, str(fresh)]}
        for revision, pod, fresh in [("old", "old-1", 1), ("new", "new-1", 1), ("old", "stale", 1)]
    ]
    prometheus = Prometheus("http://localhost:9090", 1)
    try:

        def query(endpoint, *, query, time):
            assert endpoint == "query" and time == 300
            assert "timestamp(up" in query and "<= bool 30" in query
            assert 'result="error"' in query and 'le="+Inf"' in query
            return series

        monkeypatch.setattr(prometheus, "request", query)
        kwargs = dict(
            labels='job="shop"', end=300, requests="requests_total", buckets="latency_bucket"
        )
        assert "1/2" in prometheus.scrape_issue(target, pods, **kwargs)
        series.append({"metric": {"rollout_hash": "old", "pod": "old-2"}, "value": [1, "0"]})
        assert "1/2" in prometheus.scrape_issue(target, pods, **kwargs)
        series[-1]["value"][1] = "1"
        assert prometheus.scrape_issue(target, pods, **kwargs) is None
    finally:
        prometheus.close()
