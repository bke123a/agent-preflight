from pydantic import ValidationError

from preflight.domain import Cohort, Decision, Outcome, Policy, evaluate


def evaluate_window(policy: Policy, stable: Cohort, canary: Cohort, telemetry: dict) -> Decision:
    overall = evaluate(policy, stable, canary)
    if not policy.endpoint_gates:
        return overall

    checks = list(overall.checks)
    outcomes = {overall.outcome}
    for name, thresholds in policy.endpoint_gates.items():
        evidence = telemetry.get("endpoints", {}).get(name, {})
        try:
            baseline = Cohort.model_validate(evidence.get("stable"))
            candidate = Cohort.model_validate(evidence.get("canary"))
        except ValidationError:
            outcomes.add(Outcome.INSUFFICIENT)
            checks.append(f"{name} · 缺少两版完整的请求、错误或延迟指标。")
            continue
        decision = evaluate(thresholds, baseline, candidate)
        outcomes.add(decision.outcome)
        checks.extend(f"{name} · {check}" for check in decision.checks)

    if Outcome.REGRESSION in outcomes:
        return Decision(
            outcome=Outcome.REGRESSION, reason="灰度指标触发阈值，建议中止发布。", checks=checks
        )
    if Outcome.INSUFFICIENT in outcomes:
        return Decision(
            outcome=Outcome.INSUFFICIENT, reason="灰度指标证据不足，维持当前流量。", checks=checks
        )
    return overall.model_copy(update={"checks": checks})
