from unittest.mock import Mock

from preflight.live.provenance import verify_source
from preflight.live.rollout import Argo, ServiceTarget


def test_verify_source_checks_each_serving_replica_and_recorded_commit():
    old, new = ("sha256:" + letter * 64 for letter in ("a", "b"))
    before, after = "1" * 40, "2" * 40
    kube = Mock()
    argo = Argo(
        kube,
        ServiceTarget(
            namespace="inventory",
            name="stock",
            route="stock",
            stable_service="stock-stable",
            canary_service="stock-canary",
            container="stock",
            repository="org/stock",
            source_revisions={old: before, new: after},
        ),
    )
    target = {
        "repository": "org/stock",
        "stable": {"hash": "old", "commit": before},
        "canary": {"hash": "new", "commit": after},
    }
    pods = {"stable": {"old-1", "old-2"}, "canary": {"new-1"}}

    def response(_method, path):
        name = path.rsplit("/", 1)[-1]
        revision = name.split("-")[0]
        return {
            "metadata": {"labels": {"rollouts-pod-template-hash": revision}},
            "status": {
                "containerStatuses": [
                    {"name": "stock", "ready": True, "imageID": images[name]},
                ]
            },
        }

    kube.request.side_effect = response
    images = {"old-1": old, "old-2": old, "new-1": f"repo@{new}"}
    assert verify_source(argo, target, pods).state == "verified"
    assert kube.request.call_count == 3
    target["canary"]["commit"] = before
    assert verify_source(argo, target, pods).state == "mismatch"
    target["canary"]["commit"] = after
    images["old-2"] = new
    assert verify_source(argo, target, pods).state == "mismatch"
    images["old-2"] = ""
    assert verify_source(argo, target, pods).state == "unverified"
