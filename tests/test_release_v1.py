import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_workflow import decide, details, drain

from preflight.api import create_app
from preflight.config import Settings
from preflight.investigation.contracts import Citation, Finding, Investigation
from preflight.investigation.synthesis import Synthesizer
from preflight.jobs import Worker
from preflight.live.github import DiffEvidence
from preflight.models import Observation, Release
from preflight.worker import setup_checkpoints


def test_oidc_scopes_claims_and_actor_are_enforced(sessions, monkeypatch):
    issuer = "https://id.example.test"
    audience = "preflight-api"
    scope = "沙箱环境/checkout-api"
    settings = Settings(
        oidc_issuer=issuer,
        oidc_jwks_url=issuer + "/keys",
        oidc_audience=audience,
        oidc_grants={"readers": {"read": [scope]}, "owners": {"read": [scope], "approve": [scope]}},
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        jwt.PyJWKClient, "get_signing_key", lambda *_: SimpleNamespace(key=key.public_key())
    )

    def token(group, **overrides):
        claims = {
            "sub": "alice",
            "iss": issuer,
            "aud": audience,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "groups": [group],
            **overrides,
        }
        return "Bearer " + jwt.encode(claims, key, algorithm="RS256", headers={"kid": "fixture"})

    with TestClient(create_app(sessions, settings)) as client:
        drain(Worker(sessions, 15))
        root = "/api/v1"
        assert client.get(root + "/releases").status_code == 401
        client.headers["Authorization"] = token("readers", aud="different-api")
        assert client.get(root + "/releases").status_code == 401
        client.headers["Authorization"] = token("readers", exp=0)
        assert client.get(root + "/releases").status_code == 401
        client.headers["Authorization"] = token("readers")
        assert {row["service"] for row in client.get(root + "/releases").json()} == {"checkout-api"}
        assert {row["service"] for row in client.get(root + "/audit").json()} == {"checkout-api"}
        release = details(client, "checkout-regression")
        assert decide(client, release).status_code == 403
        client.headers["Authorization"] = token("unmapped")
        assert client.get(root + "/releases/" + release["id"]).status_code == 404
        client.headers["Authorization"] = token("owners")
        result = decide(client, release)
        assert result.status_code == 200 and result.json()["decided_by"] == "oidc:alice"


def test_approval_refuses_update_to_investigation(sessions):
    with TestClient(create_app(sessions)) as client:
        drain(Worker(sessions, 15))
        original = details(client, "checkout-regression")
        with sessions.begin() as db:
            observation = db.get_one(Observation, UUID(original["observation"]["id"]))
            observation.investigation = Investigation(
                trace_id="test", findings=[], follow_up=[], assessment="Observed new evidence"
            ).model_dump(mode="json")
        assert decide(client, original).status_code == 409
        updated = details(client, "checkout-regression")
        result = client.post(
            f"/api/v1/releases/{updated['id']}/actions/{updated['action']['id']}/decision",
            json={
                "decision": "approve",
                "observation_id": updated["observation"]["id"],
                "evidence_version": updated["observation"]["evidence_version"],
            },
        )
        assert result.status_code == 200


def test_model_enriches_only_known_evidence():
    draft = Investigation(trace_id="example", findings=[], follow_up=[], assessment="Rule result")
    evidence = Citation(title="Observed cohort", reference="observation:1", excerpt="10 errors")
    finding = Finding(role="telemetry", state="done", summary="Sampling", citations=[evidence])
    model = Synthesizer("https://models.example.test/v1", "mock", "")
    model.close()

    def response(request):
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content)["model"] == "mock"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "assessment": "Check error timing",
                                    "evidence_ids": ids,
                                }
                            )
                        }
                    }
                ]
            },
        )

    ids = [1]
    with httpx.Client(
        base_url="https://models.example.test/v1/", transport=httpx.MockTransport(response)
    ) as client:
        model.client = client
        model.enrich(draft, [finding])
        assert draft.model_status == "generated" and draft.synthesis_citations == [evidence]
        ids[:] = [99]
        invalid = Investigation(
            trace_id="example", findings=[], follow_up=[], assessment="Rule result"
        )
        model.enrich(invalid, [finding])
        assert invalid.model_status == "unavailable" and invalid.synthesis is None
        ids[:] = [2]
        patch = DiffEvidence(
            "inventory.py",
            "https://github.com/team/service/blob/test/inventory.py#L1",
            "+return 503",
        )
        enriched = Investigation(
            trace_id="example", findings=[], follow_up=[], assessment="Rule result"
        )
        model.enrich(enriched, [finding], [patch])
        assert enriched.synthesis_citations[0].reference == patch.reference
        assert patch.patch not in enriched.model_dump_json()


def test_weiloo_model_settings(monkeypatch):
    monkeypatch.setenv("WEILOO_API_KEY", "example-key")
    monkeypatch.setenv("PREFLIGHT_MODEL_NAME", "test-model")
    settings = Settings(_env_file=None)
    assert settings.model_endpoint() == "https://ai.weiloo.com/v1"
    assert settings.model_token.get_secret_value() == "example-key"
    assert "example-key" not in str(settings)
    monkeypatch.delenv("PREFLIGHT_MODEL_NAME")
    assert Settings(_env_file=None).model_endpoint() is None


def test_manual_promotion_uses_policy_snapshot(sessions):
    with TestClient(create_app(sessions)) as client:
        with sessions.begin() as db:
            release = db.scalar(select(Release).where(Release.scenario == "catalog-healthy"))
            release.policy = {**release.policy, "version": "manual-v1", "auto_promote": False}
        worker = Worker(sessions, 15)
        drain(worker)
        pending = details(client, "catalog-healthy")
        assert pending["status"] == "approval" and pending["action"]["kind"] == "promote"
        assert decide(client, pending).status_code == 200
        drain(worker)
        next_step = details(client, "catalog-healthy")
        assert next_step["status"] == "approval" and next_step["weight"] == 50


def test_checkpoint_initializers_can_start_together(sessions):
    url = sessions.kw["bind"].url.set(drivername="postgresql")
    dsn = url.render_as_string(hide_password=False)
    barrier = Barrier(3)

    def start(_):
        barrier.wait(timeout=5)
        setup_checkpoints(dsn)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(start, range(3), timeout=15))
