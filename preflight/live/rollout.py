from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256

from preflight.domain import ActionKind
from preflight.live.kube import (
    DependencyUnavailable,
    Kubernetes,
    PatchConflict,
    Resource,
    TargetMissing,
)
from preflight.replay import Applied, Command, RolloutChanged


@dataclass(frozen=True)
class ServiceTarget:
    namespace: str
    name: str
    route: str
    canary_service: str
    stable_service: str
    container: str
    repository: str
    dependencies: tuple[str, ...] = ()
    metrics_job: str = "checkout"
    requests_metric: str = "checkout_requests_total"
    latency_bucket_metric: str = "checkout_duration_seconds_bucket"
    model_diff_enabled: bool = False
    source_revisions: dict[str, str] | None = None
    observe_only: bool = False
    scrape_max_age_seconds: int | None = None
    error_breakdown_metric: str | None = None

    @property
    def rollout(self) -> Resource:
        return Resource("argoproj.io/v1alpha1", self.namespace, "rollouts", self.name)


@dataclass(frozen=True)
class Revision:
    hash: str
    image: str
    commit: str
    payment_timeout_ms: str = ""
    publish_request: str = ""


@dataclass(frozen=True)
class Stage:
    uid: str
    spec_generation: int
    version: str
    step: int
    weight: int
    paused_at: str | None
    stable: Revision
    canary: Revision
    aborted: bool
    complete: bool
    ready: bool

    @property
    def key(self) -> str:
        raw = f"{self.uid}:{self.spec_generation}:{self.canary.hash}"
        return sha256(raw.encode()).hexdigest()

    @property
    def can_assess(self) -> bool:
        return self.paused_at is not None and 0 < self.weight < 100 and self.ready

    def binding(self) -> dict:
        return {
            "uid": self.uid,
            "spec_generation": self.spec_generation,
            "paused_at": self.paused_at,
            "stable": asdict(self.stable),
            "canary": asdict(self.canary),
        }


def template_image(template: dict, name: str) -> str:
    return next(
        (
            container["image"]
            for container in template.get("spec", {}).get("containers", [])
            if container["name"] == name
        ),
        "",
    )


def pause_time(status: dict, spec: dict, step: int) -> str | None:
    steps = spec.get("strategy", {}).get("canary", {}).get("steps", [])
    if spec.get("paused") or not (0 <= step < len(steps)) or status.get("abort"):
        return None
    pause = steps[step].get("pause")
    if not isinstance(pause, dict) or pause.get("duration") is not None:
        return None
    for condition in status.get("pauseConditions") or []:
        if condition.get("reason") == "CanaryPauseStep":
            start = condition.get("startTime")
            if start and datetime.fromisoformat(start.replace("Z", "+00:00")).tzinfo:
                return start
    return None


class Argo:
    def __init__(self, kube: Kubernetes, target: ServiceTarget) -> None:
        self.kube = kube
        self.target = target

    def serving_pods(self) -> dict[str, set[str]]:
        result = {}
        for cohort, service in (
            ("stable", self.target.stable_service),
            ("canary", self.target.canary_service),
        ):
            namespace = self.target.namespace
            slices = self.kube.request(
                "GET",
                f"/apis/discovery.k8s.io/v1/namespaces/{namespace}/endpointslices",
                params={"labelSelector": f"kubernetes.io/service-name={service}"},
            )
            pods = set()
            for item in slices["items"]:
                for endpoint in item["endpoints"]:
                    conditions = endpoint.get("conditions", {})
                    if conditions.get("ready") is False or conditions.get("terminating"):
                        continue
                    ref = endpoint.get("targetRef") or {}
                    if ref.get("kind") != "Pod" or not ref.get("name"):
                        raise DependencyUnavailable("Serving endpoint has no Pod reference")
                    pods.add(ref["name"])
            result[cohort] = pods
        if result["stable"] & result["canary"]:
            raise DependencyUnavailable("Serving endpoints overlap across rollout cohorts")
        return result

    def revision(self, uid: str, template_hash: str) -> Revision:
        resource = Resource(
            "apps/v1", self.target.namespace, "replicasets", f"{self.target.name}-{template_hash}"
        )
        replica = self.kube.get(resource)
        metadata = replica["metadata"]
        if not any(owner.get("uid") == uid for owner in metadata.get("ownerReferences", [])):
            raise TargetMissing(resource.path)
        template = replica["spec"]["template"]
        annotations = template.get("metadata", {}).get("annotations") or {}
        return Revision(
            template_hash,
            template_image(template, self.target.container),
            annotations.get("preflight.io/git-sha", ""),
            annotations.get("preflight.io/payment-timeout-ms", ""),
            annotations.get("preflight.io/publish-request", ""),
        )

    def route_weight(self) -> int:
        route = self.kube.get(
            Resource(
                "networking.istio.io/v1beta1",
                self.target.namespace,
                "virtualservices",
                self.target.route,
            )
        )
        routes = route.get("spec", {}).get("http", [])
        destinations = next(item["route"] for item in routes if item.get("name") == "primary")
        by_service = {
            item["destination"]["host"].split(".")[0]: item.get("weight", 0)
            for item in destinations
        }
        canary = by_service.get(self.target.canary_service)
        stable = by_service.get(self.target.stable_service)
        if not isinstance(canary, int) or not isinstance(stable, int) or canary + stable != 100:
            raise ValueError("Unexpected Istio traffic weights")
        return canary

    def read(self, rollout: dict | None = None) -> Stage | None:
        if rollout is None:
            rollout = self.kube.get(self.target.rollout)
        metadata, spec = rollout["metadata"], rollout["spec"]
        status = rollout.get("status", {})
        stable_hash = status.get("stableRS")
        canary_hash = status.get("currentPodHash")
        if not stable_hash or not canary_hash:
            return None
        uid = metadata["uid"]
        stable = self.revision(uid, stable_hash)
        canary = stable if stable_hash == canary_hash else self.revision(uid, canary_hash)
        template = spec["template"]
        desired_commit = (
            template.get("metadata", {}).get("annotations", {}).get("preflight.io/git-sha", "")
        )
        if (
            canary.image != template_image(template, self.target.container)
            or canary.commit != desired_commit
        ):
            return None
        observed = str(status.get("observedGeneration", ""))
        if observed and observed.isdigit() and int(observed) != metadata["generation"]:
            return None

        step = status.get("currentStepIndex", 0)
        weight = self.route_weight()
        aborted = status.get("abort", False)
        staged = pause_time(status, spec, step)
        steps = spec.get("strategy", {}).get("canary", {}).get("steps", [])
        expected = next(
            (entry["setWeight"] for entry in reversed(steps[:step]) if "setWeight" in entry), None
        )
        return Stage(
            uid=uid,
            spec_generation=metadata["generation"],
            version=metadata["resourceVersion"],
            step=step,
            weight=weight,
            paused_at=staged,
            stable=stable,
            canary=canary,
            aborted=aborted,
            complete=stable.hash == canary.hash and status.get("phase") == "Healthy",
            ready=staged is not None and expected == weight and stable.hash != canary.hash,
        )

    def current(self, command: Command) -> Stage:
        stage = self.read()
        binding = command.binding
        if stage is None or (stage.uid, stage.spec_generation, stage.canary.hash) != (
            binding["uid"],
            binding["spec_generation"],
            command.revision,
        ):
            raise RolloutChanged("发布对象或修订已变化")
        return stage

    def confirmed(self, command: Command, stage: Stage) -> Applied | None:
        if command.kind == ActionKind.ABORT and stage.aborted and stage.weight == 0:
            return Applied(stage.step, 0)
        if (
            command.kind == ActionKind.PROMOTE
            and not stage.aborted
            and stage.step > command.generation
        ):
            if stage.complete and stage.weight == 0:
                # After promotion, Argo points the stable service at the promoted version.
                return Applied(stage.step, 100)
            if stage.can_assess and stage.weight > command.weight:
                return Applied(stage.step, stage.weight, stage.binding())
        return None

    def receipt(self, command: Command) -> Applied | None:
        try:
            return self.confirmed(command, self.current(command))
        except TargetMissing as error:
            raise RolloutChanged("发布对象已不存在") from error

    def apply(self, command: Command) -> Applied | None:
        if self.target.observe_only or command.binding.get("observe_only", False):
            raise RolloutChanged("目标启用了只读观察。")
        stage = self.current(command)
        result = self.confirmed(command, stage)
        if result:
            return result
        if stage.aborted or stage.complete or stage.step > command.generation:
            return None
        if stage.step != command.generation or stage.weight != command.weight:
            raise RolloutChanged("发布阶段或流量已变化")
        if stage.paused_at != command.binding["paused_at"]:
            if stage.paused_at is None and command.kind == ActionKind.PROMOTE:
                return None  # Argo acknowledged removal of the pause and has yet to advance.
            raise RolloutChanged("灰度暂停时间已变化")
        if not stage.can_assess:
            raise RolloutChanged("当前暂停无法安全推进")
        patch = {"abort": True} if command.kind == ActionKind.ABORT else {"pauseConditions": None}
        try:
            self.kube.update_status(self.target.rollout, stage.version, patch)
        except PatchConflict:
            return None  # The next lease observes the resource again before any write.
        return None
