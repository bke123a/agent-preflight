import json
import re
from math import isclose, isfinite

from opentelemetry import trace

from preflight.investigation.contracts import ErrorRow, InvestigationRequest, ToolResult
from preflight.live.kube import DependencyUnavailable
from preflight.live.telemetry import Prometheus

tracer = trace.get_tracer(__name__)


def compare_error_outcomes(request: InvestigationRequest, prometheus: Prometheus) -> ToolResult:
    check = request.error_check
    if check is None:
        raise ValueError("Missing error outcome tool request")
    scope = request.metrics_scope
    result = ToolResult(
        request=check, status="missing", summary="服务未配置分组指标。", scope=scope
    )
    if scope is None:
        return result
    revisions = {request.stable_revision: "stable", request.canary_revision: "canary"}
    duration = int((scope.end - scope.start).total_seconds())
    if (
        len(revisions) != 2
        or any(not re.fullmatch(r"[A-Za-z0-9]{1,32}", item) for item in revisions)
        or not 1 <= duration <= 86_400
    ):
        result.summary = "观测快照缺少可核对的版本或时间窗口。"
        return result

    job = json.dumps(scope.job, ensure_ascii=False)
    labels = f'job={job},namespace="{scope.namespace}",rollout_hash=~"{"|".join(revisions)}"'
    query = (
        "sum by (rollout_hash,status_code,error_reason) "
        f"(increase({scope.metric}{{{labels}}}[{duration}s]))"
    )
    with tracer.start_as_current_span("investigation.compare_error_outcomes") as span:
        span.set_attribute("preflight.observation_id", str(request.observation_id))
        span.set_attribute("preflight.tool", check.tool)
        try:
            samples = prometheus.request("query", query=query, time=scope.end.timestamp())
            evaluate_outcomes(result, samples, revisions, request.telemetry)
        except (DependencyUnavailable, KeyError, ValueError, TypeError, IndexError):
            result.status = "unavailable"
            result.summary = "Prometheus 查询失败或响应无法解析。"
        span.set_attribute("preflight.tool_status", result.status)
    return result


def evaluate_outcomes(result: ToolResult, samples: list[dict], revisions: dict, telemetry: dict):
    result.summary = "两版缺少可与观察快照核对的分组指标。"
    groups: dict[tuple[int, str], dict[str, float]] = {}
    totals = dict.fromkeys(revisions.values(), 0.0)
    for sample in samples:
        labels = sample["metric"]
        revision = revisions.get(labels.get("rollout_hash"))
        status = labels.get("status_code", "")
        reason = labels.get("error_reason", "")
        count = float(sample["value"][1])
        if (
            revision is None
            or not re.fullmatch(r"[1-5][0-9]{2}", status)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason)
            or not isfinite(count)
            or count < 0
        ):
            continue
        totals[revision] += count
        if int(status) >= 500:
            groups.setdefault((int(status), reason), {})[revision] = count

    for version, total in totals.items():
        snapshot = telemetry[version]
        if total <= 0 or not isclose(total, snapshot["requests"], rel_tol=0.05, abs_tol=2):
            return
        grouped_errors = sum(counts.get(version, 0.0) for counts in groups.values())
        if "errors" in snapshot and not isclose(
            grouped_errors, snapshot["errors"], rel_tol=0.05, abs_tol=2
        ):
            result.summary = "分组 5xx 数与原观测的错误数不一致，无法验证假设。"
            return
    result.stable_requests = round(totals["stable"], 2)
    result.canary_requests = round(totals["canary"], 2)
    check = result.request
    selected = [
        ErrorRow(
            status_code=code,
            error_reason=reason,
            stable=round(counts.get("stable", 0), 2),
            canary=round(counts.get("canary", 0), 2),
        )
        for (code, reason), counts in groups.items()
        if (check.status_code is None or code == check.status_code)
        and (check.error_reason is None or reason == check.error_reason)
    ]
    result.rows = sorted(selected, key=lambda row: (-row.canary, -row.stable, row.error_reason))[:8]
    if check.status_code is None and check.error_reason is None:
        result.status = "observed"
        result.summary = "已读取同一观察窗口内的两版错误分布。"
        return
    stable = sum(row.stable for row in selected)
    canary = sum(row.canary for row in selected)
    if canary >= 3 and canary / totals["canary"] - stable / totals["stable"] > 0.01:
        result.status = "supports"
        result.summary = "本窗口内目标错误的请求占比在灰度版更高，支持调查假设。"
    else:
        result.status = "not_supported"
        result.summary = "本窗口未观测到目标错误在灰度版明显增加。"
