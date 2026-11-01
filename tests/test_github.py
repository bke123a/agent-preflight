import httpx
import pytest

from preflight.live.github import GitHub

BASE = "a" * 40
HEAD = "b" * 40
SECOND = "c" * 40


@pytest.fixture
def github(monkeypatch):
    client = GitHub()

    def transport(handler):
        client.client.close()
        monkeypatch.setattr(
            client,
            "client",
            httpx.Client(
                base_url="https://api.github.com",
                transport=httpx.MockTransport(handler),
            ),
        )
        return client

    yield transport
    client.close()


def target(base=BASE, head=HEAD):
    return {"repository": "team/service", "stable": {"commit": base}, "canary": {"commit": head}}


def test_compare_includes_commits_unique_pulls_and_renamed_files(github):
    def result(request):
        if "/compare/" in request.url.path:
            assert request.url.path.endswith(f"{BASE}...{HEAD}")
            return httpx.Response(
                200,
                json={
                    "status": "ahead",
                    "total_commits": 2,
                    "commits": [
                        {"sha": SECOND, "commit": {"message": "Prepare release\nDetails"}},
                        {"sha": HEAD, "commit": {"message": "Rename checkout"}},
                    ],
                    "files": [
                        {
                            "filename": "checkout.py",
                            "status": "renamed",
                            "previous_filename": "payment.py",
                            "additions": 4,
                            "deletions": 2,
                        }
                    ],
                },
            )
        assert request.url.path.endswith("/pulls")
        return httpx.Response(200, json=[{"number": 17, "title": "Release checkout"}])

    evidence = github(result).compare(target())
    assert evidence.state == "ready"
    assert [row.title for row in evidence.commits] == ["Prepare release", "Rename checkout"]
    assert [row.number for row in evidence.pulls] == [17]
    assert evidence.files[0].previous_filename == "payment.py"


def test_compare_reports_partial_pull_failures_and_bounded_history(github):
    def result(request):
        if "/compare/" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "status": "ahead",
                    "total_commits": 21,
                    "commits": [{"sha": HEAD, "commit": {"message": "Run tests"}}],
                    "files": [],
                },
            )
        return httpx.Response(403)

    evidence = github(result).compare(target())
    assert evidence.state == "partial"
    assert evidence.total_commits == 21
    assert len(evidence.notes) == 2


def test_invalid_or_identical_references_do_not_call_github(github):
    def result(_request):
        pytest.fail("No remote comparison should be made")

    client = github(result)
    assert client.compare(target(base="main")).state == "missing"
    assert client.compare(target(base=HEAD)).state == "identical"


def test_api_error_has_a_safe_fallback(github):
    client = github(lambda _request: httpx.Response(429))
    evidence = client.compare(target())
    assert evidence.state == "unavailable"
    assert not evidence.commits


def test_model_diff_uses_deployed_sha_and_known_source_paths(github):
    def result(request):
        assert request.url.path.endswith(f"{BASE}...{HEAD}")
        return httpx.Response(
            200,
            json={
                "status": "ahead",
                "total_commits": 1,
                "commits": [],
                "files": [
                    {
                        "filename": "inventory.py",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 0,
                        "patch": "@@ -10,1 +10,2 @@\n x = 1\n+return 503",
                    },
                    {
                        "filename": ".env",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 0,
                        "patch": "@@ -0,0 +1 @@\n+KEY=example",
                    },
                ],
            },
        )

    client = github(result)
    comparison = client.compare(target())
    assert "return 503" not in comparison.model_dump_json()
    [evidence] = client.diff_evidence(comparison)
    assert evidence.patch.endswith("+return 503")
    assert evidence.reference == f"https://github.com/team/service/blob/{HEAD}/inventory.py#L10-L11"
