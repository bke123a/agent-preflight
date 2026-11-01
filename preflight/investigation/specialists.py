from preflight.investigation.contracts import AgentRole, Citation, Finding, InvestigationRequest
from preflight.investigation.documents import available_time
from preflight.investigation.error_outcomes import compare_error_outcomes
from preflight.investigation.memory import IncidentMemory
from preflight.live.telemetry import Prometheus


def investigate(
    role: AgentRole,
    request: InvestigationRequest,
    memory: IncidentMemory | None = None,
    prometheus: Prometheus | None = None,
) -> Finding:
    if role == "telemetry":
        if request.task == "check_error_outcomes":
            if prometheus is None:
                return Finding(role=role, state="unavailable", summary="Prometheus 未配置。")
            result = compare_error_outcomes(request, prometheus)
            return Finding(role=role, state="done", summary=result.summary, tool_result=result)
        return telemetry(request)
    if role == "changes":
        return changes(request)
    if memory is None:
        raise RuntimeError("Incident memory is not configured")
    return history(request, memory)


def telemetry(request: InvestigationRequest) -> Finding:
    if request.task == "check_cohorts":
        return check_cohorts(request)
    stable = request.telemetry["stable"]
    canary = request.telemetry["canary"]
    finding = Finding(
        role="telemetry",
        state="done",
        summary=(
            f"灰度版错误率 {canary['error_rate']:.2f}%，稳定版 {stable['error_rate']:.2f}%。"
            f"灰度版和稳定版 P95 分别为 {canary['p95_ms']} ms 和 {stable['p95_ms']} ms。"
        ),
        citations=[
            Citation(
                title="Prometheus 观察窗口",
                reference=f"observation:{request.observation_id}",
                excerpt=(
                    f"灰度版采集 {canary['requests']} 个请求，"
                    f"错误率 {canary['error_rate']:.2f}%，P95 {canary['p95_ms']} ms。"
                    f"稳定版采集 {stable['requests']} 个请求，"
                    f"错误率 {stable['error_rate']:.2f}%，P95 {stable['p95_ms']} ms。"
                ),
            )
        ],
    )
    if canary["error_rate"] > stable["error_rate"]:
        finding.signals.append("canary_errors")
    if canary["p95_ms"] > stable["p95_ms"]:
        finding.signals.append("canary_latency")
    return finding


def check_cohorts(request: InvestigationRequest) -> Finding:
    intervals = [
        point
        for point in request.telemetry.get("points", [])
        if point.get("stable") is not None and point.get("canary") is not None
    ]
    if len(intervals) < 3:
        return Finding(
            role="telemetry",
            state="done",
            summary="同时覆盖新旧版本的趋势点不足，无法核对。",
        )
    elevated = sum(point["canary"] - point["stable"] > 1 for point in intervals)
    stable_errors = sum(point["stable"] > 1 for point in intervals)
    summary = (
        f"{len(intervals)} 个可比采样点中，{elevated} 个点的新版错误率高出旧版 1 个百分点以上。"
        f"旧版错误率超过 1% 的点有 {stable_errors} 个。"
    )
    return Finding(
        role="telemetry",
        state="done",
        summary=summary,
        citations=[
            Citation(
                title="同一观察窗口中的新旧版错误率",
                reference=f"observation:{request.observation_id}",
                excerpt=("依据为快照中的 Prometheus 错误率趋势。按渠道和失败耗时的验证仍需补查。"),
            )
        ],
    )


def changes(request: InvestigationRequest) -> Finding:
    finding = Finding(role="changes", state="done", summary="已核对两个版本的镜像和发布配置。")
    for change in request.changes:
        title = change["title"]
        finding.citations.append(
            Citation(
                title=title,
                reference=f"observation:{request.observation_id}",
                excerpt=change["path"],
            )
        )
        if title == "支付超时配置变更":
            finding.signals.append("payment_timeout")
            finding.summary = f"两版的支付超时配置从 {change['path']}。"
    comparison = request.git_comparison
    if comparison and comparison["state"] in ("ready", "partial"):
        repository = comparison["repository"]
        for commit in comparison["commits"][:4]:
            finding.citations.append(
                Citation(
                    title=commit["title"],
                    reference=f"https://github.com/{repository}/commit/{commit['sha']}",
                    excerpt=commit["sha"],
                )
            )
    return finding


def history(request: InvestigationRequest, memory: IncidentMemory) -> Finding:
    end = request.telemetry.get("window_end")
    diagnostics: dict = {}
    rows = memory.find(
        request.service,
        request.signals,
        as_of=available_time(end) if end else None,
        dependencies=request.dependencies,
        scope=request.knowledge_scope,
        diagnostics=diagnostics,
    )
    fallback = diagnostics.get("mode") == "lexical_fallback"
    return Finding(
        role="history",
        state="done",
        summary=f"找到 {len(rows)} 条相关历史案例。"
        + ("向量查询暂不可用，已使用关键词。" if fallback else ""),
        degraded=fallback,
        citations=[
            Citation(
                title=row["title"],
                reference=(
                    f"incident:{row['source']}@{row['version']}"
                    f"#L{row['start_line']}-L{row['end_line']}"
                ),
                excerpt=row["body"],
                version=row["version"],
            )
            for row in rows
        ],
        follow_up=[row["probe"] for row in rows],
    )
