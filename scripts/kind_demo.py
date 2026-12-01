"""Install the local cluster, publish checkout revisions, and exercise release decisions."""

import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = ROOT / "deploy" / "kind"
CLUSTER = "agent-preflight"
CONTEXT = f"kind-{CLUSTER}"
API = "http://127.0.0.1:8082/api/v1"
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
VERSIONS = {"v1": 150, "v2-healthy": 150, "v2-bad": 35}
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
    run("docker", "build", "--platform", "linux/amd64", "-t", "preflight-platform:0.3.0", ".")
    run("docker", "build", "--platform", "linux/amd64", "-t", "preflight-workspace:0.3.0", "web")


def install(reuse_images):
    for image in BASE_IMAGES:
        checked_image(image)
    clusters = run("kind", "get", "clusters", capture=True).decode().splitlines()
    if CLUSTER not in clusters:
        run(
            "kind",
            "create",
            "cluster",
            "--name",
            CLUSTER,
            "--image",
            NODE,
            "--config",
            str(MANIFESTS / "cluster.yaml"),
            "--wait",
            "120s",
        )

    if not reuse_images:
        build_images()

    for image in (
        *BASE_IMAGES[1:6],
        "pgvector/pgvector:0.8.1-pg17",
        *(checkout_image(version) for version in VERSIONS),
        "preflight-platform:0.3.0",
        "preflight-workspace:0.3.0",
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
        run("curl", "-fsSL", "--retry", "2", "--max-time", "60", argo_url, "-o", str(manifest))
        yaml = manifest.read_text(encoding="utf-8")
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
        "job/preflight-migrate-v03",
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
    print("Workspace ready: http://127.0.0.1:8082/")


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


def smoke():
    rollout = get("-n", "checkout", "get", "rollout", "checkout-api")
    stable = rollout["status"]["stableRS"]
    replica = get("-n", "checkout", "get", "replicaset", f"checkout-api-{stable}")
    stable_image = replica["spec"]["template"]["spec"]["containers"][0]["image"]
    stable_version = stable_image.rsplit(":", 1)[-1]
    wait_for(lambda: probe(stable_version), "stable route before release", timeout=35)

    known = {item["id"] for item in call("/releases")}
    publish("v2-bad")
    broken = wait_for(lambda: settled(known, "approval"), "regression approval")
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
    healthy = wait_for(lambda: settled(known, "promoted"), "healthy promotion")
    confirmations = [
        event["details"]["weight"]
        for event in healthy["events"]
        if event["kind"] == "action_confirmed"
    ]
    if confirmations != [100, 50]:
        raise RuntimeError(f"Expected exactly two promotions: {confirmations}")
    wait_for(lambda: probe(next_version), "Envoy to route to the new stable version", timeout=35)
    print("Kind smoke passed: abort, supersession, and promotion.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("up")
    setup.add_argument("--reuse-images", action="store_true", help="Use existing local images")
    start = commands.add_parser("publish")
    start.add_argument("version", choices=VERSIONS)
    commands.add_parser("smoke")
    args = parser.parse_args()
    if args.command == "up":
        install(args.reuse_images)
    elif args.command == "publish":
        publish(args.version)
    else:
        smoke()


if __name__ == "__main__":
    main()
