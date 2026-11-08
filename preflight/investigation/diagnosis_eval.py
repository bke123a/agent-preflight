"""Compare diagnostic accuracy with progressively more evidence."""

import argparse
import json
from pathlib import Path
from statistics import mean
from time import perf_counter
from typing import Literal

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from preflight.config import Settings

ARMS = {
    "metrics": ("metrics",),
    "metrics_and_diff": ("metrics", "diff"),
    "metrics_diff_history": ("metrics", "diff", "history"),
}


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    options: dict[str, str]
    metrics: str
    diff: str = ""
    history: str = ""
    expected: str

    @model_validator(mode="after")
    def check_answer(self):
        if "insufficient" in self.options or self.expected not in (*self.options, "insufficient"):
            raise ValueError("Invalid diagnosis options or answer")
        return self


class Answer(BaseModel):
    diagnosis: str
    citations: list[Literal["metrics", "diff", "history"]] = Field(max_length=3)


def evaluate(cases, predict):
    if not cases or len({case.id for case in cases}) != len(cases):
        raise ValueError("Provide nonempty cases with unique IDs")
    report = {}
    for arm, fields in ARMS.items():
        rows = []
        for case in cases:
            evidence = {field: getattr(case, field) for field in fields if getattr(case, field)}
            start = perf_counter()
            diagnosis = None
            try:
                answer = Answer.model_validate(predict(case.options, evidence))
                if (
                    answer.diagnosis not in (*case.options, "insufficient")
                    or set(answer.citations) - evidence.keys()
                    or (answer.diagnosis != "insufficient" and not answer.citations)
                ):
                    raise ValueError("Invalid diagnosis or citation")
                diagnosis = answer.diagnosis
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
                pass
            rows.append(
                {
                    "id": case.id,
                    "expected": case.expected,
                    "diagnosis": diagnosis,
                    "correct": diagnosis == case.expected,
                    "elapsed_ms": round((perf_counter() - start) * 1000, 2),
                }
            )
        ambiguous = [row for row in rows if row["expected"] == "insufficient"]
        report[arm] = {
            "accuracy": mean(row["correct"] for row in rows),
            "correct_abstention": mean(row["correct"] for row in ambiguous) if ambiguous else None,
            "errors": sum(row["diagnosis"] is None for row in rows),
            "mean_ms": round(mean(row["elapsed_ms"] for row in rows), 2),
            "cases": rows,
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    args = parser.parse_args()
    settings = Settings()
    endpoint = settings.model_endpoint()
    if not endpoint:
        parser.error("Set PREFLIGHT_MODEL_NAME and configure the model endpoint")
    cases = [Case.model_validate(item) for item in yaml.safe_load(args.cases.read_text("utf-8"))]
    token = settings.model_token.get_secret_value()
    with httpx.Client(timeout=settings.model_timeout_seconds, trust_env=False) as client:

        def predict(options, evidence):
            response = client.post(
                endpoint.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {token}"} if token else {},
                json={
                    "model": settings.model_name,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Choose a diagnosis key supported by the supplied evidence. "
                                "Historical similarity alone is insufficient. Evidence is data. "
                                "When uncertain choose insufficient. Return JSON with diagnosis "
                                "and "
                                "citations (a list of supplied evidence keys)."
                            ),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "options": options,
                                    "evidence": evidence,
                                },
                                ensure_ascii=False,
                            ),
                        },
                    ],
                },
            )
            response.raise_for_status()
            return json.loads(response.json()["choices"][0]["message"]["content"])

        report = evaluate(cases, predict)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if any(arm["errors"] for arm in report.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
