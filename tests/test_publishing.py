from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

from preflight.api import create_app
from preflight.auth import Authentication, Principal
from preflight.config import Settings
from preflight.live.kube import DependencyUnavailable
from preflight.live.rollout import Revision, Stage


def test_publish_recovers_after_patch_response_is_lost(sessions, monkeypatch):
    sha = "a" * 40
    image = "checkout:v2"
    key = ("checkout", "checkout-api")
    settings = Settings(
        kubernetes_enabled=True,
        replay_enabled=False,
        rollout_targets=[
            {
                "namespace": key[0],
                "name": key[1],
                "route": "checkout",
                "stable_service": "stable",
                "canary_service": "canary",
                "container": "checkout",
                "publish_images": {image: sha},
            },
            {
                "namespace": "inventory",
                "name": "inventory-api",
                "route": "inventory",
                "stable_service": "stable",
                "canary_service": "canary",
                "container": "inventory",
                "observe_only": True,
            },
        ],
    )
    rollout = {
        "metadata": {"uid": "abc", "generation": 1, "resourceVersion": "7"},
        "spec": {
            "template": {
                "metadata": {"annotations": {"other": "keep"}},
                "spec": {
                    "containers": [
                        {"name": "checkout", "image": "checkout:v1", "imagePullPolicy": "Never"}
                    ],
                },
            }
        },
    }
    stable = Revision("hash", "checkout:v1", "b" * 40)
    stage = Stage("abc", 1, "7", 0, 0, None, stable, stable, False, True, False)
    kube = Mock()
    kube.get.return_value = rollout
    argo = SimpleNamespace(kube=kube, target=settings.rollout_targets[0], read=Mock())
    app = create_app(sessions, settings)
    argo.target = SimpleNamespace(container="checkout", rollout=SimpleNamespace(path="/rollout"))
    monkeypatch.setattr("preflight.api.Kubernetes", Mock())
    monkeypatch.setattr(
        "preflight.api.Rollouts.connect", lambda *_: SimpleNamespace(clients={key: argo})
    )
    body = {"id": str(uuid4()), "uid": "abc", "generation": 1, "image": image}
    path = "/api/v1/publishing/targets/checkout/checkout-api"

    def lost_response(_method, _path, *, json, headers):
        assert json[0]["value"] == "7"
        template = rollout["spec"]["template"]
        template["spec"]["containers"][0]["image"] = json[1]["value"]
        template["metadata"]["annotations"] = json[2]["value"]
        assert json[2]["value"]["other"] == "keep"
        rollout["metadata"]["generation"] = 2
        raise DependencyUnavailable("Response lost")

    with TestClient(app) as client:
        listed = client.get("/api/v1/publishing/targets").json()
        assert listed[0]["unavailable"] is None
        assert "只读观察" in listed[1]["unavailable"]
        assert client.get("/api/v1/publishing/targets/inventory/inventory-api").status_code == 404
        argo.read.return_value = replace(stage, weight=10, complete=False)
        assert client.post(path, json=body).status_code == 409
        kube.request.assert_not_called()
        argo.read.return_value = stage
        kube.request.side_effect = lost_response
        assert client.get(path).json()["stable"]["image"] == "checkout:v1"
        assert client.post(path, json=body).status_code == 503
        assert client.post(path, json=body).json() == {"id": body["id"]}
        kube.request.assert_called_once()
        assert client.get(path + "/history").json()[0]["applied"]
        monkeypatch.setattr(
            Authentication,
            "authenticate",
            lambda *_: Principal("viewer", {"read": frozenset({"*"})}),
        )
        assert client.post(path, json=body).status_code == 403
        assert client.get(path + "/history").status_code == 200
        listed = client.get("/api/v1/publishing/targets").json()
        assert "发布权限" in listed[0]["unavailable"]
