from statistics import mean
from time import perf_counter

from pydantic import AwareDatetime, BaseModel, Field

from preflight.investigation.contracts import Signal
from preflight.investigation.memory import IncidentMemory
from preflight.investigation.search import SearchMode

MODES: tuple[SearchMode, ...] = ("lexical", "vector", "hybrid")


class EvaluationCase(BaseModel):
    name: str
    service: str
    as_of: AwareDatetime
    signals: list[Signal] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    query: str = ""
    expected: list[str] = Field(min_length=1)


def evaluate(memory: IncidentMemory, cases: list[EvaluationCase], top_k: int) -> dict:
    if not cases:
        raise ValueError("At least one evaluation case is required")
    report = {}
    for mode in MODES:
        results = []
        for case in cases:
            started = perf_counter()
            hits = memory.find(
                case.service,
                case.signals,
                as_of=case.as_of,
                dependencies=case.dependencies,
                query=case.query,
                mode=mode,
                top_k=top_k,
            )
            elapsed_ms = round((perf_counter() - started) * 1000, 2)
            returned = [f"{row['source']}@{row['version']}" for row in hits]
            matched = set(returned).intersection(case.expected)
            first = next((index for index, hit in enumerate(returned, 1) if hit in matched), None)
            citations = [
                f"{row['source']}@{row['version']}#L{row['start_line']}-L{row['end_line']}"
                for row in hits
            ]
            results.append(
                {
                    "case": case.name,
                    "expected": case.expected,
                    "returned": returned,
                    "citations": citations,
                    "recall": len(matched) / len(set(case.expected)),
                    "reciprocal_rank": 1 / first if first else 0.0,
                    "elapsed_ms": elapsed_ms,
                }
            )
        report[mode] = {
            "recall_at_k": mean(row["recall"] for row in results),
            "mrr": mean(row["reciprocal_rank"] for row in results),
            "mean_ms": round(mean(row["elapsed_ms"] for row in results), 2),
            "cases": results,
        }
    return {"top_k": top_k, "case_count": len(cases), "modes": report}
