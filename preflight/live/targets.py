import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, model_validator

from preflight.config import Settings
from preflight.domain import Policy
from preflight.live.kube import DependencyUnavailable, Kubernetes
from preflight.live.rollout import Argo, ServiceTarget

DNS = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$"
METRIC = r"^[a-zA-Z_:][a-zA-Z0-9_:]*$"
PUBLISH_IMAGE = re.compile(
    r"[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}|"
    r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9_][A-Za-z0-9_.-]*"
)
DEFAULT_POLICY = Policy(version="kubernetes-checkout-v1", window_minutes=2, minimum_requests=30)


class TargetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    namespace: str = Field(max_length=40, pattern=DNS)
    name: str = Field(max_length=63, pattern=DNS)
    route: str = Field(max_length=63, pattern=DNS)
    canary_service: str = Field(max_length=63, pattern=DNS)
    stable_service: str = Field(max_length=63, pattern=DNS)
    container: str = Field(max_length=63, pattern=DNS)
    repository: str = Field(default="", pattern=r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?$")
    dependencies: tuple[str, ...] = Field(default=(), max_length=12)
    metrics_job: str = Field(default="checkout", min_length=1, max_length=100)
    requests_metric: str = Field(default="checkout_requests_total", pattern=METRIC)
    latency_bucket_metric: str = Field(default="checkout_duration_seconds_bucket", pattern=METRIC)
    model_diff_enabled: bool = False
    source_revisions: dict[str, str] | None = Field(default=None, max_length=100)
    publish_images: dict[str, str] = Field(default_factory=dict, max_length=50)
    observe_only: bool = False
    scrape_max_age_seconds: int | None = Field(default=None, ge=5, le=300)
    error_breakdown_metric: str | None = Field(default=None, max_length=120, pattern=METRIC)
    policy: Policy = Field(default_factory=lambda: Policy(auto_promote=False))

    @model_validator(mode="after")
    def distinct_services(self):
        if self.canary_service == self.stable_service:
            raise ValueError("Canary and stable services must be distinct")
        if any(
            len(image) > 512
            or not PUBLISH_IMAGE.fullmatch(image)
            or not re.fullmatch(r"[0-9a-f]{40}", commit)
            for image, commit in self.publish_images.items()
        ):
            raise ValueError("Publish images require an explicit image reference and full Git SHA")
        if self.source_revisions is not None and (
            not self.repository
            or any(
                not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                or not re.fullmatch(r"[0-9a-f]{40}", commit)
                for digest, commit in self.source_revisions.items()
            )
        ):
            raise ValueError("Source revisions need a repository, digests and full Git SHAs")
        return self


def configured_targets(settings: Settings) -> dict[tuple[str, str], TargetConfig]:
    items = (
        [TargetConfig.model_validate(item) for item in settings.rollout_targets]
        if settings.rollout_targets
        else [
            TargetConfig(
                namespace=settings.rollout_namespace,
                name=settings.rollout_name,
                route=settings.rollout_route,
                canary_service=settings.rollout_canary_service,
                stable_service=settings.rollout_stable_service,
                container=settings.rollout_container,
                repository=settings.github_repository,
                dependencies=tuple(settings.rollout_dependencies),
                policy=DEFAULT_POLICY,
            )
        ]
    )
    targets = {(item.namespace, item.name): item for item in items}
    if len(targets) != len(items):
        raise ValueError("Duplicate rollout target")
    if len({(item.namespace, item.metrics_job) for item in items}) != len(items):
        raise ValueError("Rollouts in the same namespace must use distinct Prometheus jobs")
    return targets


@dataclass(frozen=True)
class Rollouts:
    clients: dict[tuple[str, str], Argo]

    @classmethod
    def connect(cls, kube: Kubernetes, targets: dict[tuple[str, str], TargetConfig]):
        return cls(
            {
                key: Argo(
                    kube, ServiceTarget(**item.model_dump(exclude={"policy", "publish_images"}))
                )
                for key, item in targets.items()
            }
        )

    def for_binding(self, target: dict) -> Argo:
        argo = self.clients.get((target.get("namespace"), target.get("name")))
        if not argo or any(
            target.get(key) != getattr(argo.target, key)
            for key in ("route", "stable_service", "canary_service", "container")
        ):
            raise DependencyUnavailable("Stored rollout target no longer matches configuration")
        return argo
