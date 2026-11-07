from statistics import mean
from time import perf_counter

from pydantic import AwareDatetime, BaseModel, Field

from preflight.investigation.contracts import Signal
from preflight.investigation.memory import IncidentMemory
from preflight.investigation.search import SearchMode

MODES: tuple[SearchMode, ...] = ("lexical", "vector", "hybrid_baseline", "hybrid")


class EvaluationCase(BaseModel):
    name: str
    service: str
    as_of: AwareDatetime
    signals: list[Signal] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    query: str = ""
    scope: str = ""
    expected: list[str]


def evaluate(memory: IncidentMemory, cases: list[EvaluationCase], top_k: int) -> dict:
    if not cases:
        raise ValueError("At least one evaluation case is required")
    report = {}
    originals: dict[tuple[str, str], list[str]] = {}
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
                scope=case.scope,
            )
            elapsed_ms = round((perf_counter() - started) * 1000, 2)
            returned = [f"{row['source']}@{row['version']}" for row in hits]
            matched = set(returned).intersection(case.expected)
            first = next((index for index, hit in enumerate(returned, 1) if hit in matched), None)
            citations = []
            for hit in hits:
                key = hit["source"], hit["version"]
                if key not in originals:
                    originals[key] = (memory.get(*key) or "").splitlines()
                start, end = hit["start_line"], hit["end_line"]
                citations.append(
                    {
                        "reference": f"{key[0]}@{key[1]}#L{start}-L{end}",
                        "valid": "\n".join(originals[key][start - 1 : end]) == hit["body"],
                    }
                )
            results.append(
                {
                    "case": case.name,
                    "expected": case.expected,
                    "returned": returned,
                    "citations": citations,
                    "recall": len(matched) / len(set(case.expected)) if case.expected else None,
                    "reciprocal_rank": (1 / first if first else 0.0) if case.expected else None,
                    "precision": len(matched) / len(returned) if returned else 0.0,
                    "false_positive": bool(hits) if not case.expected else None,
                    "elapsed_ms": elapsed_ms,
                }
            )
        positives = [row for row in results if row["recall"] is not None]
        negatives = [row for row in results if row["false_positive"] is not None]
        citations = [citation for row in results for citation in row["citations"]]
        report[mode] = {
            "recall_at_k": mean(row["recall"] for row in positives) if positives else None,
            "mrr": mean(row["reciprocal_rank"] for row in positives) if positives else None,
            "precision_at_k": mean(row["precision"] for row in positives) if positives else None,
            "negative_false_positive_rate": (
                mean(row["false_positive"] for row in negatives) if negatives else None
            ),
            "citation_accuracy": mean(item["valid"] for item in citations) if citations else None,
            "mean_ms": round(mean(row["elapsed_ms"] for row in results), 2),
            "cases": results,
        }
    return {"top_k": top_k, "case_count": len(cases), "modes": report}
