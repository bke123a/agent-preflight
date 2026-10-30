from preflight.domain import Cohort, Outcome, Policy, evaluate


def test_low_sample_does_not_pass_with_zero_errors():
    stable = Cohort(requests=400, errors=1, p95_ms=300)
    canary = Cohort(requests=199, errors=0, p95_ms=260)
    assert evaluate(Policy(), stable, canary).outcome == Outcome.INSUFFICIENT


def test_boundary_is_inclusive_and_relative_latency_is_checked():
    stable = Cohort(requests=200, errors=2, p95_ms=300)
    canary = Cohort(requests=200, errors=4, p95_ms=450)
    assert evaluate(Policy(), stable, canary).outcome == Outcome.PASS
    assert evaluate(Policy(), stable, canary.model_copy(update={"p95_ms": 451})).outcome == (
        Outcome.REGRESSION
    )
