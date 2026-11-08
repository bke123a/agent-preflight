"""Install the local cluster, publish checkout revisions, and exercise release decisions."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = ROOT / "deploy" / "kind"
CLUSTER = os.getenv("PREFLIGHT_KIND_CLUSTER", "agent-preflight")
CONTEXT = f"kind-{CLUSTER}"
WEB_PORT = int(os.getenv("PREFLIGHT_KIND_PORT", "8082"))
API = f"http://127.0.0.1:{WEB_PORT}/api/v1"
ARGO = "v1.8.3"
ISTIO = "1.25.5"
NODE = "kindest/node:v1.32.2"
BASE_IMAGES = (
    NODE,
    f"quay.io/argoproj/argo-rollouts:{ARGO}",
    f"istio/pilot:{ISTIO}",
    f"istio/proxyv2:{ISTIO}",
    "prom/prometheus:v3.5.0",
    "postgres:17-alpine",
    "python:3.12-slim",
    "node:24-alpine",
    "nginx:1.28-alpine",
    "pgvector/pgvector:0.8.1-pg17",
)
VERSIONS = {"v1": 150, "v2-healthy": 150, "v2-bad": 35, "v3-priority": 150}
opener = build_opener(ProxyHandler({}))


def run(*arguments, capture=False, data=None):
    return subprocess.run(
        arguments,
        cwd=ROOT,
        input=data,
        stdout=subprocess.PIPE if capture else None,
        check=True,
    ).stdout


def kubectl(*arguments, **options):
    return run("kubectl", "--context", CONTEXT, *arguments, **options)


def get(*arguments):
    return json.loads(kubectl(*arguments, "-o", "json", capture=True))


def apply(name):
    kubectl("apply", "-f", str(MANIFESTS / name))


def patch(resource, name, namespace, operations):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "patch.json"
        path.write_text(json.dumps(operations), encoding="utf-8")
        kubectl("-n", namespace, "patch", resource, name, "--type=json", "--patch-file", str(path))


def checkout_image(version):
    return f"preflight-checkout:{version}"


def source_commit():
    # Only identify a build as a Git commit when its checkout source matches that commit.
    status = run("git", "status", "--porcelain", "--", "examples/checkout", capture=True)
    return "" if status.strip() else run("git", "rev-parse", "HEAD", capture=True).decode().strip()


def load_image(image):
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / "image.tar"
        run("docker", "save", "--platform", "linux/amd64", "--output", str(archive), image)
        run("kind", "load", "image-archive", "--name", CLUSTER, str(archive))


def checked_image(image):
    result = subprocess.run(
        ["docker", "image", "inspect", image],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode:
        run("docker", "pull", "--platform", "linux/amd64", image)


def build_images():
    commit = source_commit()
    for version, timeout in VERSIONS.items():
        run(
            "docker",
            "build",
            "--platform",
            "linux/amd64",
            "--build-arg",
            f"CHECKOUT_VERSION={version}",
            "--build-arg",
            f"PAYMENT_TIMEOUT_MS={timeout}",
            "--build-arg",
            f"SOURCE_REVISION={commit}",
            "-t",
            checkout_image(version),
            str(ROOT / "examples" / "checkout"),
        )
    run(
        "docker",
        "build",
        "--platform",
        "linux/amd64",
        "--build-arg",
        f"PIP_INDEX_URL={os.getenv('PREFLIGHT_PIP_INDEX_URL', 'https://pypi.org/simple')}",
        "-t",
        "preflight-platform:1.1.0",
        ".",
    )
    run("docker", "build", "--platform", "linux/amd64", "-t", "preflight-workspace:1.1.0", "web")


def install(reuse_images):
    for image in BASE_IMAGES:
        checked_image(image)
    clusters = run("kind", "get", "clusters", capture=True).decode().splitlines()
    if CLUSTER not in clusters:
        config = (MANIFESTS / "cluster.yaml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cluster.yaml"
            path.write_text(
                config.replace("hostPort: 8082", f"hostPort: {WEB_PORT}"), encoding="utf-8"
            )
            run(
                "kind",
                "create",
                "cluster",
                "--name",
                CLUSTER,
                "--image",
                NODE,
                "--config",
                str(path),
                "--wait",
                "120s",
            )

    if not reuse_images:
        build_images()

    for image in (
        *BASE_IMAGES[1:6],
        "pgvector/pgvector:0.8.1-pg17",
        *(checkout_image(version) for version in VERSIONS),
        "preflight-platform:1.1.0",
        "preflight-workspace:1.1.0",
    ):
        load_image(image)

    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": "argo-rollouts"},
    }
    kubectl("apply", "-f", "-", data=json.dumps(namespace).encode())
    argo_url = (
        f"https://raw.githubusercontent.com/argoproj/argo-rollouts/{ARGO}/manifests/install.yaml"
    )
    with tempfile.TemporaryDirectory() as directory:
        manifest = Path(directory) / "argo.yaml"
        local_manifest = os.getenv("PREFLIGHT_ARGO_MANIFEST")
        if not local_manifest:
            run(
                "curl",
                "-fsSL",
                "--retry",
                "2",
                "--retry-all-errors",
                "--max-time",
                "60",
                argo_url,
                "-o",
                str(manifest),
            )
        yaml = Path(local_manifest or manifest).read_text(encoding="utf-8")
        image = "quay.io/argoproj/argo-rollouts:latest"
        if image not in yaml and f"quay.io/argoproj/argo-rollouts:{ARGO}" not in yaml:
            raise RuntimeError("Argo manifest controller image changed")
        yaml = yaml.replace(image, f"quay.io/argoproj/argo-rollouts:{ARGO}").replace(
            "imagePullPolicy: Always",
            "imagePullPolicy: IfNotPresent",
        )
        manifest.write_text(yaml, encoding="utf-8")
        kubectl("-n", "argo-rollouts", "apply", "-f", str(manifest))
    kubectl(
        "-n", "argo-rollouts", "rollout", "status", "deployment/argo-rollouts", "--timeout=120s"
    )
    run(
        "istioctl",
        "--context",
        CONTEXT,
        "install",
        "-y",
        "--set",
        "profile=minimal",
        "--set",
        f"tag={ISTIO}",
        "--set",
        "meshConfig.defaultConfig.holdApplicationUntilProxyStarts=true",
    )
    apply("namespaces.yaml")
    # Preserve the current rollout. Argo owns service selectors and route weights.
    rollout = kubectl(
        "-n",
        "checkout",
        "get",
        "rollout",
        "checkout-api",
        "--ignore-not-found",
        "-o",
        "name",
        capture=True,
    )
    if not rollout.strip():
        apply("checkout.yaml")
        kubectl(
            "-n",
            "checkout",
            "wait",
            "--for=jsonpath={.status.phase}=Healthy",
            "rollout/checkout-api",
            "--timeout=120s",
        )
    apply("monitoring.yaml")
    apply("platform.yaml")
    commit = source_commit()
    images = {}
    for version in VERSIONS:
        image = checkout_image(version)
        revision = (
            run(
                "docker",
                "image",
                "inspect",
                image,
                "--format",
                '{{index .Config.Labels "org.opencontainers.image.revision"}}',
                capture=True,
            )
            .decode()
            .strip()
        )
        if len(revision) == 40:
            images[image] = revision
    target = {
        "namespace": "checkout",
        "name": "checkout-api",
        "route": "checkout",
        "stable_service": "checkout-stable",
        "canary_service": "checkout-canary",
        "container": "checkout",
        "repository": "bke123a/agent-preflight" if commit else "",
        "dependencies": ["payment-provider"],
        "publish_images": images,
        "policy": {
            "version": "kubernetes-checkout-v1",
            "window_minutes": 2,
            "minimum_requests": 30,
            "auto_promote": True,
        },
    }
    patch(
        "configmap",
        "preflight",
        "preflight",
        [
            {"op": "add", "path": "/data/PREFLIGHT_ROLLOUT_TARGETS", "value": json.dumps([target])},
        ],
    )
    apply("investigation.yaml")
    kubectl("-n", "preflight", "rollout", "status", "statefulset/knowledge", "--timeout=120s")
    for agent in ("telemetry", "changes", "history"):
        kubectl(
            "-n", "preflight", "rollout", "status", f"deployment/agent-{agent}", "--timeout=120s"
        )
    kubectl("-n", "preflight", "rollout", "status", "statefulset/postgres", "--timeout=120s")
    apply("migrate.yaml")
    kubectl(
        "-n",
        "preflight",
        "wait",
        "--for=condition=complete",
        "job/preflight-migrate-v11",
        "--timeout=120s",
    )
    apply("application.yaml")
    for namespace, deployment in (
        ("monitoring", "prometheus"),
        ("preflight", "api"),
        ("preflight", "worker"),
        ("preflight", "web"),
        ("checkout", "checkout-traffic"),
    ):
        kubectl("-n", namespace, "rollout", "status", f"deployment/{deployment}", "--timeout=120s")
    print(f"Workspace ready: http://127.0.0.1:{WEB_PORT}/")


def publish(version):
    rollout = get("-n", "checkout", "get", "rollout", "checkout-api")
    image = checkout_image(version)
    commit = (
        run(
            "docker",
            "image",
            "inspect",
            image,
            "--format",
            '{{index .Config.Labels "org.opencontainers.image.revision"}}',
            capture=True,
        )
        .decode()
        .strip()
    )
    template = rollout["spec"]["template"]
    index = next(
        index
        for index, item in enumerate(template["spec"]["containers"])
        if item["name"] == "checkout"
    )
    annotations = dict(template["metadata"].get("annotations") or {})
    annotations.update(
        {
            "preflight.io/git-sha": commit if len(commit) == 40 else "",
            "preflight.io/demo-run": uuid4().hex,
            "preflight.io/payment-timeout-ms": str(VERSIONS[version]),
        }
    )
    patch(
        "rollout",
        "checkout-api",
        "checkout",
        [
            {
                "op": "test",
                "path": "/metadata/resourceVersion",
                "value": rollout["metadata"]["resourceVersion"],
            },
            {
                "op": "replace",
                "path": f"/spec/template/spec/containers/{index}/image",
                "value": image,
            },
            {"op": "add", "path": "/spec/template/metadata/annotations", "value": annotations},
        ],
    )


def call(path, payload=None):
    request = Request(
        API + path,
        None if payload is None else json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with opener.open(request, timeout=10) as response:
        return json.load(response)


def wait_for(callback, description, timeout=150):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = callback()
        if result:
            return result
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {description}")


def settled(known, status):
    for release in call("/releases"):
        if release["id"] not in known and release["status"] == status:
            return call(f"/releases/{release['id']}")
    return None


def decide(release):
    return call(
        f"/releases/{release['id']}/actions/{release['action']['id']}/decision",
        {
            "observation_id": release["observation"]["id"],
            "evidence_version": release["observation"].get("evidence_version"),
            "decision": "approve",
            "note": "kind smoke",
        },
    )


def probe(expected):
    result = json.loads(
        kubectl(
            "-n",
            "checkout",
            "exec",
            "deploy/checkout-traffic",
            "-c",
            "traffic",
            "--",
            "python",
            "traffic.py",
            "--rate",
            "30",
            "--seconds",
            "3",
            capture=True,
        )
    )
    if result == {f"{expected}:200": 90}:
        print(f"Traffic verified: {result}", flush=True)
        return True
    return False


def verify_promotion_windows(release):
    observations = {item["id"]: item for item in release["observations"]}
    policy_approvals = [
        event["details"]["observation_id"]
        for event in reversed(release["events"])
        if event["kind"] == "policy_approved"
    ]
    evidence = []
    for weight in (10, 50):
        stage = [item for item in observations.values() if item["weight"] == weight]
        completed = [
            item["telemetry"]["promotion_progress"]
            for item in stage
            if item["telemetry"].get("promotion_progress", {}).get("passed") == 2
        ]
        if len(completed) != 1:
            raise RuntimeError(f"Expected one completed pair of observations at {weight}%")
        first, second = (observations[key] for key in completed[0]["observations"])
        first_end = datetime.fromisoformat(first["telemetry"]["window_end"])
        second_start = datetime.fromisoformat(second["telemetry"]["window_start"])
        if (
            first["weight"] != weight
            or second["weight"] != weight
            or first["outcome"] != "pass"
            or second["outcome"] != "pass"
            or first_end > second_start
            or first["telemetry"]["promotion_progress"]["passed"] != 1
        ):
            raise RuntimeError(f"Invalid promotion evidence at {weight}%")
        evidence.append(second["id"])
        print(f"Independent observations at {weight}%: {first['id']}, {second['id']}")
    if policy_approvals != evidence:
        raise RuntimeError(f"Promotion decisions did not use the final windows: {policy_approvals}")


def smoke(*, continuous=False):
    rollout = get("-n", "checkout", "get", "rollout", "checkout-api")
    stable = rollout["status"]["stableRS"]
    replica = get("-n", "checkout", "get", "replicaset", f"checkout-api-{stable}")
    stable_image = replica["spec"]["template"]["spec"]["containers"][0]["image"]
    stable_version = stable_image.rsplit(":", 1)[-1]
    wait_for(lambda: probe(stable_version), "stable route before release", timeout=35)

    known = {item["id"] for item in call("/releases")}
    publish("v2-bad")

    def surveyed():
        release = settled(known, "approval")
        return release if release and release["observation"].get("investigation") else None

    broken = wait_for(surveyed, "regression approval with A2A evidence")
    investigation = broken["observation"]["investigation"]
    if any(
        finding["state"] != "done" or not finding["task_id"]
        for finding in investigation["findings"]
    ):
        raise RuntimeError(f"Incomplete investigation: {investigation}")
    print(f"A2A investigation trace: {investigation['trace_id']}", flush=True)
    observed = broken["observation"]["telemetry"]
    if observed["canary"]["error_rate"] <= 2 or observed["stable"]["error_rate"] > 2:
        raise RuntimeError(f"Unexpected error rates: {observed['stable']}, {observed['canary']}")
    print(f"Prometheus stable={observed['stable']} canary={observed['canary']}", flush=True)
    decide(broken)
    wait_for(lambda: settled(known, "aborted"), "Argo abort")
    route = get("-n", "checkout", "get", "virtualservice", "checkout")
    if [item.get("weight", 0) for item in route["spec"]["http"][0]["route"]] != [100, 0]:
        raise RuntimeError("Istio did not restore stable traffic")
    wait_for(lambda: probe(stable_version), "Envoy to restore stable traffic", timeout=35)

    known = {item["id"] for item in call("/releases")}
    publish("v2-bad")
    stale = wait_for(lambda: settled(known, "approval"), "approval to invalidate")
    known.add(stale["id"])
    next_version = "v1" if stable_version == "v2-healthy" else "v2-healthy"
    if continuous:
        policy_path = "/targets/checkout/checkout-api/policies"
        policies = call(policy_path)
        previous = (
            policies["revisions"][0]["policy"] if policies["revisions"] else policies["default"]
        )
        call(
            policy_path,
            {
                **previous,
                "version": f"smoke-{uuid4().hex[:12]}",
                "window_minutes": 1,
                "consecutive_passes": 2,
                "auto_promote": True,
            },
        )
    publish(next_version)
    try:
        decide(stale)
    except HTTPError as error:
        if error.code != 409:
            raise
        print("Superseded approval returned HTTP 409", flush=True)
    else:
        raise RuntimeError("Superseded approval was accepted")
    wait_for(
        lambda: call(f"/releases/{stale['id']}")["status"] == "superseded", "superseded release"
    )
    healthy = wait_for(
        lambda: settled(known, "promoted"), "healthy promotion", timeout=420 if continuous else 150
    )
    confirmations = [
        event["details"]["weight"]
        for event in healthy["events"]
        if event["kind"] == "action_confirmed"
    ]
    if confirmations != [100, 50]:
        raise RuntimeError(f"Expected exactly two promotions: {confirmations}")
    if continuous:
        verify_promotion_windows(healthy)
    wait_for(lambda: probe(next_version), "Envoy to route to the new stable version", timeout=35)
    print("Kind smoke passed: abort, supersession, and promotion.", flush=True)


def resilience():
    known = {item["id"] for item in call("/releases")}
    history = get("-n", "preflight", "get", "deployment", "agent-history")
    replicas = history["spec"]["replicas"]
    try:
        kubectl("-n", "preflight", "scale", "deployment/agent-history", "--replicas=0")
        kubectl(
            "-n",
            "preflight",
            "wait",
            "--for=delete",
            "pod",
            "-l",
            "app=agent-history",
            "--timeout=60s",
        )
        publish("v2-bad")
        kubectl("-n", "preflight", "delete", "pod", "-l", "app=worker", "--wait=false")

        def degraded():
            release = settled(known, "approval")
            if release and release["observation"].get("investigation"):
                return release
            return None

        release = wait_for(degraded, "worker restart and degraded investigation")
        findings = release["observation"]["investigation"]["findings"]
        states = {finding["role"]: finding["state"] for finding in findings}
        if states != {"telemetry": "done", "changes": "done", "history": "unavailable"}:
            raise RuntimeError(f"Unexpected agent states: {states}")
        if release["weight"] != 10:
            raise RuntimeError("A degraded investigation changed canary traffic")
        decide(release)
        wait_for(lambda: settled(known, "aborted"), "abort during agent outage")
        print(f"Worker restart and agent degradation verified: {release['id']}", flush=True)
    finally:
        kubectl("-n", "preflight", "scale", "deployment/agent-history", f"--replicas={replicas}")
        kubectl("-n", "preflight", "rollout", "status", "deployment/agent-history", "--timeout=60s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("up")
    setup.add_argument("--reuse-images", action="store_true", help="Use existing local images")
    start = commands.add_parser("publish")
    start.add_argument("version", choices=VERSIONS)
    smoke_command = commands.add_parser("smoke")
    smoke_command.add_argument("--continuous", action="store_true")
    commands.add_parser("resilience")
    args = parser.parse_args()
    if args.command == "up":
        install(args.reuse_images)
    elif args.command == "publish":
        publish(args.version)
    elif args.command == "smoke":
        smoke(continuous=args.continuous)
    else:
        resilience()


if __name__ == "__main__":
    main()
