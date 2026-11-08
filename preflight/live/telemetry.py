import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite

import httpx

from preflight.domain import Cohort, Policy
from preflight.live.github import GitComparison
from preflight.live.kube import DependencyUnavailable
from preflight.live.targets import METRIC


@dataclass(frozen=True)
class Assessment:
    stable: Cohort
    canary: Cohort
    telemetry: dict
    changes: list[dict]
    unavailable: str | None = None
    git_comparison: GitComparison | None = None


def snapshot(stable: Cohort, canary: Cohort, **details) -> dict:
    def serialize(cohort: Cohort) -> dict:
        return {**cohort.model_dump(), "error_rate": round(cohort.error_rate, 2)}

    return {"stable": serialize(stable), "canary": serialize(canary), **details}


class Prometheus:
    def __init__(self, url: str, timeout: float) -> None:
        self.client = httpx.Client(base_url=url, timeout=timeout, trust_env=False)

    def close(self) -> None:
        self.client.close()

    def request(self, endpoint: str, **params) -> list[dict]:
        try:
            response = self.client.get(f"/api/v1/{endpoint}", params=params)
            response.raise_for_status()
            payload = response.json()
            if payload["status"] != "success":
                raise ValueError("Query failed")
            return payload["data"]["result"]
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise DependencyUnavailable("Prometheus 查询暂时不可用。") from error

    def observe(
        self, target: dict, policy: Policy, *, serving_pods: dict[str, set[str]] | None = None
    ) -> Assessment:
        end = datetime.now(UTC).timestamp()
        pause = datetime.fromisoformat(target["paused_at"]).timestamp()
        minimum_duration = policy.minimum_observation_seconds
        if policy.consecutive_passes > 1:
            minimum_duration = max(minimum_duration, policy.window_minutes * 60)
        if end - pause < minimum_duration:
            message = f"当前阶段未达到 {minimum_duration} 秒的最短观察时长。"
            empty = Cohort(requests=0, errors=0, p95_ms=0)
            telemetry = snapshot(
                empty,
                empty,
                source="Prometheus · Kubernetes",
                points=[],
                window_minutes=0,
                collection_issue=message,
            )
            return Assessment(empty, empty, telemetry, revision_changes(target), message)
        window = max(1, min(policy.window_minutes * 60, int(end - pause)))
        start = end - window

        # Match ReplicaSet hashes discovered from the actual rollout. Escape namespace values
        # before placing them in PromQL; the Kubernetes client uses independently scoped RBAC.
        hashes = {target["stable"]["hash"], target["canary"]["hash"]}
        if any(not value.isalnum() for value in hashes) or len(hashes) != 2:
            raise ValueError("Invalid rollout cohort hashes")
        namespace = target["namespace"]
        if not namespace or not all(ch.isalnum() or ch == "-" for ch in namespace):
            raise ValueError("Invalid Kubernetes namespace")
        job = json.dumps(target.get("metrics_job", "checkout"), ensure_ascii=False)
        requests = target.get("requests_metric", "checkout_requests_total")
        buckets = target.get("latency_bucket_metric", "checkout_duration_seconds_bucket")
        if not all(re.fullmatch(METRIC, metric) for metric in (requests, buckets)):
            raise ValueError("Invalid rollout metric name")
        labels = f'job={job},namespace="{namespace}",rollout_hash=~"{"|".join(sorted(hashes))}"'
        if serving_pods is not None:
            pods = serving_pods["stable"] | serving_pods["canary"]
            pod_pattern = "|".join(re.escape(pod) for pod in sorted(pods))
            labels += f",pod=~{json.dumps(pod_pattern or 'a^', ensure_ascii=False)}"
        totals = f"sum by (rollout_hash) (increase({requests}{{{labels}}}[{window}s]))"
        errors = (
            f'sum by (rollout_hash) (increase({requests}{{{labels},result="error"}}[{window}s]))'
        )
        latency = (
            "histogram_quantile(0.95, sum by (rollout_hash,le) "
            f"(increase({buckets}{{{labels}}}[{window}s])))"
        )
        trend_window = min(20, max(window // 3, 4))
        trend = (
            f'100 * sum by (rollout_hash) (rate({requests}{{{labels},result="error"}}'
            f"[{trend_window}s])) / sum by (rollout_hash) "
            f"(rate({requests}{{{labels}}}[{trend_window}s]))"
        )
        coverage = f"min by (rollout_hash) (min_over_time(up{{{labels}}}[{min(window, 12)}s]))"

        try:
            with ThreadPoolExecutor(max_workers=5) as pool:
                totals_task, errors_task, latency_task, coverage_task = [
                    pool.submit(self.request, "query", query=query, time=end)
                    for query in (totals, errors, latency, coverage)
                ]
                trend_task = pool.submit(
                    self.request,
                    "query_range",
                    query=trend,
                    start=min(start + trend_window, end),
                    end=end,
                    step=max(3, window // 40),
                )
                results = [
                    values(task.result())
                    for task in (
                        totals_task,
                        errors_task,
                        latency_task,
                        coverage_task,
                    )
                ]
                series = trend_task.result()
            stable, canary = (cohort(target[key]["hash"], results) for key in ("stable", "canary"))
            issue = collection_issue(hashes, results)
            if serving_pods is not None:
                issue = (
                    self.scrape_issue(
                        target,
                        serving_pods,
                        labels=labels,
                        end=end,
                        requests=requests,
                        buckets=buckets,
                    )
                    or issue
                )
        except DependencyUnavailable:
            stable = canary = Cohort(requests=0, errors=0, p95_ms=0)
            issue = "Prometheus 无法返回完整指标，保持当前灰度。"
            series = []

        endpoints = {}
        if policy.endpoint_gates and not issue:
            try:
                endpoints = self.endpoints(policy, target, labels, requests, buckets, window, end)
            except DependencyUnavailable:
                endpoints = {}
        telemetry = snapshot(
            stable,
            canary,
            source="Prometheus · Kubernetes",
            window_minutes=round(window / 60, 2),
            window_start=datetime.fromtimestamp(start, UTC).isoformat(),
            window_end=datetime.fromtimestamp(end, UTC).isoformat(),
            queries={
                "requests": totals,
                "errors": errors,
                "latency": latency,
                "coverage": coverage,
            },
            points=chart_points(series, target["stable"]["hash"], target["canary"]["hash"], end),
            collection_issue=issue,
            endpoints=endpoints,
        )
        return Assessment(stable, canary, telemetry, revision_changes(target), issue)

    def endpoints(self, policy, target, labels, requests, buckets, window, end):
        pattern = "|".join(re.escape(name) for name in policy.endpoint_gates)
        labels += f",endpoint=~{json.dumps(pattern, ensure_ascii=False)}"
        queries = (
            f"sum by (rollout_hash,endpoint) (increase({requests}{{{labels}}}[{window}s]))",
            "sum by (rollout_hash,endpoint) "
            f'(increase({requests}{{{labels},result="error"}}[{window}s]))',
            "histogram_quantile(0.95, sum by (rollout_hash,endpoint,le) "
            f"(increase({buckets}{{{labels}}}[{window}s])))",
        )
        with ThreadPoolExecutor(max_workers=3) as pool:
            tasks = [pool.submit(self.request, "query", query=query, time=end) for query in queries]
            series = [task.result() for task in tasks]
        names = ("stable", "canary")
        output = {}
        for endpoint in policy.endpoint_gates:
            results = [
                values([row for row in rows if row["metric"].get("endpoint") == endpoint])
                for rows in series
            ]
            if all(target[role]["hash"] in samples for role in names for samples in results):
                baseline, candidate = (
                    cohort(target[role]["hash"], [*results, {}]) for role in names
                )
                output[endpoint] = snapshot(baseline, candidate)
        return output

    def scrape_issue(
        self,
        target: dict,
        expected: dict[str, set[str]],
        *,
        labels: str,
        end: float,
        requests: str,
        buckets: str,
    ) -> str | None:
        maximum_age = target["scrape_max_age_seconds"]
        health = (
            f"min by (rollout_hash,pod) ((up{{{labels}}} == bool 1) * "
            f"(time() - timestamp(up{{{labels}}}) <= bool {maximum_age}))"
        )
        # Each serving Pod needs a fresh request series, an error series (possibly zero),
        # and the terminal histogram bucket to participate in the same comparison.
        series = (
            f"{requests}{{{labels}}}",
            f'{requests}{{{labels},result="error"}}',
            f'{buckets}{{{labels},le="+Inf"}}',
        )
        query = health + "".join(
            f" and on (rollout_hash,pod) max by (rollout_hash,pod) "
            f"(time() - timestamp({selector}) <= {maximum_age})"
            for selector in series
        )
        result = self.request("query", query=query, time=end)
        fresh: dict[str, set[str]] = {}
        for row in result:
            series = row["metric"]
            if series.get("pod") and float(row["value"][1]) == 1:
                fresh.setdefault(series["rollout_hash"], set()).add(series["pod"])
        gaps = []
        for cohort, pods in expected.items():
            revision = target[cohort]["hash"]
            cohort_name = "稳定版" if cohort == "stable" else "灰度版"
            if not pods:
                gaps.append(f"{cohort_name}没有就绪的服务端点")
                continue
            missing = pods - fresh.get(revision, set())
            if missing:
                gaps.append(f"{cohort_name}缺少 {len(missing)}/{len(pods)} 个 Pod 的新鲜指标")
        return "；".join(gaps) if gaps else None


def values(items: list[dict]) -> dict[str, float]:
    result = {}
    for item in items:
        value = float(item["value"][1])
        if isfinite(value):
            result[item["metric"]["rollout_hash"]] = value
    return result


def collection_issue(hashes: set[str], results: list[dict[str, float]]) -> str | None:
    totals, errors, latency, coverage = results
    if any(coverage.get(value) != 1 for value in hashes):
        return "有版本缺少健康的监控采集，保持当前灰度。"
    for revision in hashes:
        if totals.get(revision, 0) > 0 and (revision not in errors or revision not in latency):
            return "有版本缺少错误率或延迟指标，保持当前灰度。"
    return None


def cohort(revision: str, results: list[dict[str, float]]) -> Cohort:
    totals, errors, latency, _coverage = results
    count = max(0, round(totals.get(revision, 0)))
    failed = max(0, round(errors.get(revision, 0)))
    return Cohort(
        requests=count,
        errors=min(count, failed),
        p95_ms=max(0, round(latency.get(revision, 0) * 1_000)),
    )


def chart_points(series: list[dict], stable: str, canary: str, end: float) -> list[dict]:
    points: dict[float, dict] = {}
    for item in series:
        revision = item["metric"]["rollout_hash"]
        for moment, raw in item["values"]:
            value = float(raw)
            row = points.setdefault(
                moment,
                {
                    "minutes_ago": round((end - moment) / 60, 2),
                    "stable": None,
                    "canary": None,
                },
            )
            if isfinite(value):
                row["stable" if revision == stable else "canary"] = round(value, 3)
    return [points[moment] for moment in sorted(points)]


def revision_changes(target: dict) -> list[dict]:
    stable, canary = target["stable"], target["canary"]
    repository = target["repository"]
    known_commits = all(
        len(revision["commit"]) == 40 and all(ch in "0123456789abcdef" for ch in revision["commit"])
        for revision in (stable, canary)
    )
    url = None
    if repository and known_commits and stable["commit"] != canary["commit"]:
        url = f"https://github.com/{repository}/compare/{stable['commit']}...{canary['commit']}"
    changes = [
        {
            "pull_request": "",
            "title": "服务容器镜像变更",
            "path": f"{stable['image']} → {canary['image']}",
            "source": "Kubernetes ReplicaSet 与构建注解",
            "revision": canary["commit"],
            "url": url,
        }
    ]
    old_timeout, new_timeout = stable.get("payment_timeout_ms"), canary.get("payment_timeout_ms")
    if old_timeout and new_timeout and old_timeout != new_timeout:
        changes.append(
            {
                "pull_request": "",
                "title": "支付超时配置变更",
                "path": f"{old_timeout} ms → {new_timeout} ms",
                "source": "Kubernetes 构建参数注解",
                "revision": canary["commit"],
            }
        )
    return changes
