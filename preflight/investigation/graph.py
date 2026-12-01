import asyncio
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from opentelemetry import trace

from preflight.investigation.a2a import AgentClient
from preflight.investigation.contracts import Finding, Investigation, InvestigationRequest
from preflight.investigation.synthesis import Synthesizer

tracer = trace.get_tracer(__name__)


class State(TypedDict, total=False):
    request: dict
    telemetry: dict
    changes: dict
    history: dict
    verification: dict
    result: dict


class InvestigationFlow:
    def __init__(
        self, client: AgentClient, checkpointer, synthesizer: Synthesizer | None = None
    ) -> None:
        self.client = client
        self.synthesizer = synthesizer
        graph = StateGraph(State)
        graph.add_node("telemetry", self.telemetry)
        graph.add_node("changes", self.changes)
        graph.add_node("history", self.history)
        graph.add_node("check_cohorts", self.check_cohorts)
        graph.add_node("summarize", self.summarize)
        graph.add_edge(START, "telemetry")
        graph.add_edge(START, "changes")
        graph.add_edge(["telemetry", "changes"], "history")
        graph.add_conditional_edges("history", self.after_history)
        graph.add_edge("check_cohorts", "summarize")
        graph.add_edge("summarize", END)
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
            self.synthesizer.enrich(
                result, [*results, result.verification] if result.verification else results
            )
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
