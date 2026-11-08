import os
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

from preflight.auth import Principal
from preflight.database import connect
from preflight.investigation import memory as memory_module
from preflight.investigation.documents import parse_document
from preflight.investigation.evaluation import EvaluationCase, evaluate
from preflight.investigation.library import library_router
from preflight.investigation.memory import IncidentMemory, RevisionConflict


def example():
    return (
        files("preflight.investigation")
        .joinpath("corpus", "checkout-client-timeout.md")
        .read_text(encoding="utf-8")
    )


def test_markdown_references_original_lines_and_normalizes_newlines():
    source = example()
    report = parse_document(source.replace("\n", "\r\n"))
    assert report.digest == parse_document(source).digest
    for section in report.sections:
        assert (
            "\n".join(source.splitlines()[section.start_line - 1 : section.end_line])
            == section.body
        )
    with pytest.raises(ValueError, match="expires_at"):
        parse_document(
            source.replace(
                "signals:",
                "expires_at: 2025-01-01T00:00:00Z\nsignals:",
            )
        )


@pytest.fixture
def memory():
    url = os.getenv("PREFLIGHT_KNOWLEDGE_TEST_URL")
    if not url:
        pytest.skip("Set PREFLIGHT_KNOWLEDGE_TEST_URL for pgvector integration tests")
    if not (make_url(url).database or "").endswith("_test"):
        raise ValueError("Use an isolated database ending in _test")
    sessions = connect(url)
    store = IncidentMemory(sessions)
    store.setup(seed=False)
    yield store
    sessions.kw["bind"].dispose()


def test_library_upload_search_delete_and_preserve_citations(memory):
    source = f"upload-{uuid4().hex}"
    service = f"service-{uuid4().hex}"
    scope = f"checkout/{service}"
    actor = Principal("reviewer", dict.fromkeys(("read", "review"), frozenset({scope})))
    app = FastAPI()
    app.include_router(library_router(memory, lambda: actor, {scope: []}))
    original = example().replace("checkout-client-timeout", source).replace("checkout-api", service)
    archive = "/api/v1/knowledge"
    path = f"{archive}/documents/{source}/1"
    lookup = {"scope": scope, "query": "支付超时"}
    with TestClient(app) as client:
        params = {"scope": scope, "markdown": original}
        assert len(client.post(f"{archive}/preview", json=params).json()["sections"]) == 4
        assert client.post(f"{archive}/documents", json=params).json()["created"] is True
        assert client.post(f"{archive}/documents", json=params).json()["created"] is False
        revised = original.replace('version: "1"', 'version: "2"')
        assert (
            client.post(f"{archive}/documents", json={**params, "markdown": revised}).json()[
                "created"
            ]
            is True
        )
        assert client.get(path).json()["markdown"] == parse_document(original).markdown
        assert client.post(f"{archive}/search", json=lookup).json()[0]["source"] == source
        actor = Principal("viewer", {"read": frozenset({scope})})
        assert client.delete(path).status_code == 403
        actor = Principal("outsider", {"read": frozenset({"other/*"})})
        assert client.get(path).status_code == 404
        assert client.get(f"{archive}/documents").json() == []
        actor = Principal("reviewer", dict.fromkeys(("read", "review"), frozenset({scope})))
        assert client.delete(path).status_code == 200
        assert client.post(f"{archive}/search", json=lookup).json() == []
        assert client.post(f"{archive}/documents", json=params).status_code == 409
        assert memory.get(source, "1", scope) == parse_document(original).markdown
        assert memory.get(source, "2", scope) == parse_document(revised).markdown
        assert all(
            row["deleted_by"] == "reviewer" for row in client.get(f"{archive}/documents").json()
        )


def test_versioned_retrieval_obeys_availability_scope_and_expiry(memory):
    source = f"checkout-{uuid4().hex}"
    service = f"service-{uuid4().hex}"
    dependency = f"provider-{uuid4().hex}"
    text = (
        example()
        .replace("checkout-client-timeout", source)
        .replace("checkout-api", service)
        .replace("payment-provider", dependency)
    )
    original = parse_document(text)
    corrected = parse_document(
        text.replace('version: "1"', 'version: "2"').replace(
            "2026-01-01T00:00:00Z",
            "2026-02-01T00:00:00Z\nexpires_at: 2026-04-01T00:00:00Z",
        )
    )
    assert memory.import_documents([original, corrected]) == 2
    assert memory.import_documents([original]) == 0
    with pytest.raises(RevisionConflict):
        memory.import_documents([parse_document(text.replace("新版", "灰度版"))])
    assert memory.get(source, "1") == original.markdown

    signals = ["canary_errors", "payment_timeout"]
    for mode in ("lexical", "vector", "hybrid"):
        early = memory.find(service, signals, as_of=datetime(2026, 1, 10, tzinfo=UTC), mode=mode)
        assert [(hit["source"], hit["version"]) for hit in early] == [(source, "1")]
        assert early[0]["probe"]
    as_of = datetime(2026, 3, 1, tzinfo=UTC)
    assert memory.find(service, signals, as_of=as_of)[0]["version"] == "2"
    assert not memory.find("unrelated-service", signals, as_of=as_of)
    shared = memory.find("unrelated-service", signals, as_of=as_of, dependencies=[dependency])
    assert any(hit["source"] == source for hit in shared)
    assert not memory.find(service, signals, as_of=datetime(2026, 4, 1, tzinfo=UTC))


def test_hybrid_recovers_from_vector_sql_failure(memory, monkeypatch):
    source = f"checkout-{uuid4().hex}"
    service = f"service-{uuid4().hex}"
    document = parse_document(
        example().replace("checkout-client-timeout", source).replace("checkout-api", service)
    )
    with memory.sessions.begin() as db:
        memory.store(db, document, f"checkout/{service}")
    monkeypatch.setattr(memory_module, "GROUNDED_VECTOR", text("SELECT nonexistent_column"))
    diagnostics = {}
    assert [
        hit["source"]
        for hit in memory.find(
            service, ["payment_timeout"], scope=f"checkout/{service}", diagnostics=diagnostics
        )
    ] == [source]
    assert diagnostics == {"mode": "lexical_fallback"}
    assert memory.find(service, ["payment_timeout"], scope=f"other/{service}") == []


def test_bilingual_benchmark_checks_recall_negative_cases_and_citations(memory):
    benchmark = Path(__file__).resolve().parents[1] / "examples" / "knowledge"
    memory.import_documents(
        [parse_document(path.read_text("utf-8")) for path in (benchmark / "benchmark").glob("*.md")]
    )
    cases = [
        EvaluationCase.model_validate(case)
        for case in yaml.safe_load((benchmark / "bilingual-cases.yaml").read_text("utf-8"))
    ]
    modes = evaluate(memory, cases, 2)["modes"]
    assert modes["hybrid"]["recall_at_k"] >= 0.875
    assert modes["hybrid"]["recall_at_k"] > modes["hybrid_baseline"]["recall_at_k"]
    assert modes["hybrid"]["negative_false_positive_rate"] == 0
    assert modes["hybrid"]["citation_accuracy"] == 1
