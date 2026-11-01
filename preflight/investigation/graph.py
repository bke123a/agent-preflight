import asyncio
from typing import Literal, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from opentelemetry import trace

from preflight.investigation.a2a import AgentClient
from preflight.investigation.contracts import (
    Finding,
    Investigation,
    InvestigationRequest,
    ToolResult,
)
from preflight.investigation.synthesis import Synthesizer
from preflight.live.github import GitComparison, GitHub

tracer = trace.get_tracer(__name__)


class State(TypedDict, total=False):
    request: dict
    telemetry: dict
    changes: dict
    history: dict
    verification: dict
    draft: dict
    tool_result: dict
    result: dict


class InvestigationFlow:
    def __init__(
        self,
        client: AgentClient,
        checkpointer,
        synthesizer: Synthesizer | None = None,
        github: GitHub | None = None,
    ) -> None:
        self.client = client
        self.synthesizer = synthesizer
        self.github = github
        graph = StateGraph(State)
        graph.add_node("telemetry", self.telemetry)
        graph.add_node("changes", self.changes)
        graph.add_node("history", self.history)
        graph.add_node("check_cohorts", self.check_cohorts)
        graph.add_node("summarize", self.summarize)
        graph.add_node("verify_hypothesis", self.verify_hypothesis)
        graph.add_node("finalize", self.finalize)
        graph.add_edge(START, "telemetry")
        graph.add_edge(START, "changes")
        graph.add_edge(["telemetry", "changes"], "history")
        graph.add_conditional_edges("history", self.after_history)
        graph.add_edge("check_cohorts", "summarize")
        graph.add_conditional_edges("summarize", self.after_summary)
        graph.add_edge("verify_hypothesis", "finalize")
        graph.add_edge("finalize", END)
        self.graph = graph.compile(checkpointer=checkpointer)

    def telemetry(self, state: State) -> State:
        request = InvestigationRequest.model_validate(state["request"])
        return {"telemetry": asyncio.run(self.client.send("telemetry", request)).model_dump()}

    def changes(self, state: State) -> State:
        request = InvestigationRequest.model_validate(state["request"])
        return {"changes": asyncio.run(self.client.send("changes", request)).model_dump()}

    def history(self, state: State) -> State:
        request = InvestigationRequest.model_validate(state["request"])
        first = Finding.model_validate(state["telemetry"])
        second = Finding.model_validate(state["changes"])
        request.signals = list(dict.fromkeys([*first.signals, *second.signals]))
        return {"history": asyncio.run(self.client.send("history", request)).model_dump()}

    def after_history(self, state: State) -> Literal["check_cohorts", "summarize"]:
        telemetry = Finding.model_validate(state["telemetry"])
        if state["history"]["citations"] and "canary_errors" in telemetry.signals:
            return "check_cohorts"
        return "summarize"

    def check_cohorts(self, state: State) -> State:
        request = InvestigationRequest.model_validate(state["request"])
        request.task = "check_cohorts"
        return {"verification": asyncio.run(self.client.send("telemetry", request)).model_dump()}

    def summarize(self, state: State) -> State:
        results = [
            Finding.model_validate(state[role]) for role in ("telemetry", "changes", "history")
        ]
        assessment = (
            "支付超时配置与错误率上升同时出现。可按建议查询验证两者关系。"
            if "payment_timeout" in results[1].signals and "canary_errors" in results[0].signals
            else "已汇总调查证据。请结合当前指标与待补查项判断故障原因。"
        )
        current = trace.get_current_span().get_span_context()
        result = Investigation(
            trace_id=format(current.trace_id, "032x"),
            findings=results,
            follow_up=results[2].follow_up,
            assessment=assessment,
            verification=Finding.model_validate(state["verification"])
            if state.get("verification")
            else None,
        )
        if self.synthesizer:
            request = InvestigationRequest.model_validate(state["request"])
            diff = []
            if request.model_diff_enabled:
                result.model_diff_status = "missing"
                if self.github and request.git_comparison:
                    with tracer.start_as_current_span("investigation.git_diff") as span:
                        try:
                            diff = self.github.diff_evidence(
                                GitComparison.model_validate(request.git_comparison)
                            )
                        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                            result.model_diff_status = "unavailable"
                        else:
                            if diff:
                                result.model_diff_status = "available"
                        span.set_attribute("preflight.diff_status", result.model_diff_status)
                        span.set_attribute("preflight.diff_hunks", len(diff))
            self.synthesizer.enrich(
                result, [*results, result.verification] if result.verification else results, diff
            )
        return {"draft": result.model_dump(mode="json")}

    def after_summary(self, state: State) -> Literal["verify_hypothesis", "finalize"]:
        return "verify_hypothesis" if state["draft"].get("model_tool_request") else "finalize"

    def verify_hypothesis(self, state: State) -> State:
        request = InvestigationRequest.model_validate(state["request"])
        check = Investigation.model_validate(state["draft"]).model_tool_request
        if check is None:
            raise ValueError("Missing verification request")
        if request.metrics_scope is None:
            result = ToolResult(request=check, status="missing", summary="服务未配置分组指标。")
        else:
            request.task = "check_error_outcomes"
            request.error_check = check
            finding = asyncio.run(self.client.send("telemetry", request))
            result = finding.tool_result
            if result is None or result.request != check or result.scope != request.metrics_scope:
                result = ToolResult(
                    request=check,
                    status="unavailable",
                    summary="遥测 Agent 未返回有效补查结果。",
                    scope=request.metrics_scope,
                )
            result.elapsed_ms = finding.elapsed_ms
            result.task_id = finding.task_id
        return {"tool_result": result.model_dump(mode="json")}

    def finalize(self, state: State) -> State:
        result = Investigation.model_validate(state["draft"])
        if state.get("tool_result"):
            result.tool_result = ToolResult.model_validate(state["tool_result"])
        return {"result": result.model_dump(mode="json")}

    def run(self, request: InvestigationRequest) -> Investigation:
        config = {"configurable": {"thread_id": str(request.observation_id)}}
        with tracer.start_as_current_span("release.investigation") as span:
            span.set_attribute("preflight.release_id", str(request.release_id))
            span.set_attribute("preflight.observation_id", str(request.observation_id))
            checkpoint = self.graph.get_state(config)
            if checkpoint.values.get("result"):
                return Investigation.model_validate(checkpoint.values["result"])
            input_state = None if checkpoint.next else {"request": request.model_dump(mode="json")}
            result = self.graph.invoke(input_state, config)
            return Investigation.model_validate(result["result"])
