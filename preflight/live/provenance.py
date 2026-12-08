import re
from typing import Literal

from pydantic import BaseModel, Field

from preflight.live.kube import DependencyUnavailable, TargetMissing
from preflight.live.rollout import Argo

DIGEST = re.compile(r"(?:[^\s@]+@)?(sha256:[0-9a-f]{64})")


class SourceEvidence(BaseModel):
    state: Literal["verified", "unverified", "mismatch"]
    detail: str
    images: dict[str, str] = Field(default_factory=dict)


def verify_source(argo: Argo, target: dict, pods: dict[str, set[str]] | None) -> SourceEvidence:
    mappings = argo.target.source_revisions
    if mappings is None:
        return SourceEvidence(state="unverified", detail="未配置镜像摘要与构建提交的映射。")
    if target.get("repository") != argo.target.repository:
        return SourceEvidence(state="mismatch", detail="当前仓库配置与发布快照不一致。")
    images = {}
    try:
        cohorts = pods if pods is not None else argo.serving_pods()
        for role in ("stable", "canary"):
            revision = target[role]
            if not cohorts[role]:
                break
            digests = set()
            for name in sorted(cohorts[role]):
                pod = argo.kube.request(
                    "GET", f"/api/v1/namespaces/{argo.target.namespace}/pods/{name}"
                )
                labels = pod["metadata"].get("labels", {})
                status = next(
                    (
                        item
                        for item in pod.get("status", {}).get("containerStatuses", [])
                        if item["name"] == argo.target.container and item.get("ready")
                    ),
                    {},
                )
                match = DIGEST.fullmatch(status.get("imageID", ""))
                if labels.get("rollouts-pod-template-hash") != revision["hash"] or not match:
                    break
                digests.add(match[1])
            else:
                if len(digests) != 1:
                    return SourceEvidence(
                        state="mismatch", detail="同一版本的服务实例运行了不同的镜像摘要。"
                    )
                digest = digests.pop()
                images[role] = digest
                if mappings.get(digest) is None:
                    break
                if mappings[digest] != revision.get("commit", "").lower():
                    return SourceEvidence(
                        state="mismatch",
                        detail="运行镜像的构建提交与发布注解不一致。",
                        images=images,
                    )
                continue
            break
    except (DependencyUnavailable, TargetMissing, KeyError, TypeError):
        return SourceEvidence(
            state="unverified", detail="暂时无法读取就绪实例的运行镜像。", images=images
        )
    else:
        if len(images) == 2 and all(digest in mappings for digest in images.values()):
            return SourceEvidence(
                state="verified", detail="两版运行镜像均匹配登记的构建提交。", images=images
            )
    return SourceEvidence(
        state="unverified", detail="缺少就绪实例、镜像摘要或对应的构建记录。", images=images
    )
