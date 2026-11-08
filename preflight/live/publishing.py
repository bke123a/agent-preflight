from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import String, cast, func, select
from sqlalchemy.dialects.postgresql import insert

from preflight.auth import Principal
from preflight.live.kube import DependencyUnavailable, PatchConflict, TargetMissing
from preflight.models import PublishRequest, Release
from preflight.releases import Conflict

REQUEST_ANNOTATION = "preflight.io/publish-request"
COMMIT_ANNOTATION = "preflight.io/git-sha"


class Publish(BaseModel):
    id: UUID
    uid: str = Field(min_length=1, max_length=80)
    generation: int = Field(ge=1)
    image: str = Field(min_length=1, max_length=512)


def publish_router(principal, transaction, targets):
    router = APIRouter(prefix="/api/v1/publishing", tags=["publishing"])

    def permitted(key, user):
        target = targets.get(key)
        if not target or target.observe_only or not target.publish_images:
            raise HTTPException(404, "该服务未启用页面发布。")
        user.require("publish", *key)
        return target

    @router.get("/targets")
    def list_targets(user: Principal = Depends(principal)):
        return [
            {
                "namespace": ns,
                "service": name,
                "unavailable": (
                    "该服务处于只读观察模式，发布由业务方管理。"
                    if target.observe_only
                    else "该服务尚未登记候选镜像。"
                    if not target.publish_images
                    else "当前账号缺少该服务的发布权限。"
                    if not user.allows("publish", ns, name)
                    else None
                ),
            }
            for (ns, name), target in targets.items()
            if user.allows("read", ns, name)
        ]

    @router.get("/targets/{namespace}/{service}")
    def preview(namespace: str, service: str, request: Request, user=Depends(principal)):
        key = namespace, service
        target = permitted(key, user)
        argo = request.app.state.rollouts.clients[key]
        rollout, stage = read(argo)
        return {
            "uid": stage.uid if stage else rollout["metadata"]["uid"],
            "generation": rollout["metadata"]["generation"],
            "stable": stage.stable if stage else None,
            "blocked": blocked(rollout, stage),
            "images": [
                {"image": image, "commit": commit}
                for image, commit in target.publish_images.items()
            ],
        }

    @router.post("/targets/{namespace}/{service}")
    def start(
        namespace: str,
        service: str,
        payload: Publish,
        request: Request,
        user=Depends(principal),
        db=Depends(transaction),
    ):
        key = namespace, service
        target = permitted(key, user)
        argo = request.app.state.rollouts.clients[key]
        commit = target.publish_images.get(payload.image)
        if commit is None:
            raise HTTPException(422, "候选镜像不在发布清单内，请刷新后重试。")
        if target.source_revisions is not None and commit not in target.source_revisions.values():
            raise HTTPException(422, "候选提交缺少镜像来源记录。")
        fields = {
            "namespace": namespace,
            "service": service,
            "actor": user.actor,
            "uid": payload.uid,
            "generation": payload.generation,
            "image": payload.image,
            "commit": commit,
        }
        with db.begin():
            db.execute(
                insert(PublishRequest).values(id=payload.id, **fields).on_conflict_do_nothing()
            )
        with db.begin():
            saved = db.get_one(PublishRequest, payload.id, with_for_update=True)
            if any(getattr(saved, key) != value for key, value in fields.items()):
                raise Conflict("发布请求已被使用，请重新预览。")
            if saved.applied_at is None:
                apply(argo, saved)
                saved.applied_at = db.scalar(select(func.clock_timestamp()))
        return {"id": saved.id}

    @router.get("/targets/{namespace}/{service}/history")
    def history(namespace: str, service: str, user=Depends(principal), db=Depends(transaction)):
        user.require("read", namespace, service)
        rows = db.execute(
            select(PublishRequest, Release.id)
            .outerjoin(
                Release,
                (
                    Release.target["canary"]["publish_request"].astext
                    == cast(PublishRequest.id, String)
                )
                & (Release.environment == PublishRequest.namespace)
                & (Release.service == PublishRequest.service)
                & (Release.target["canary"]["image"].astext == PublishRequest.image)
                & (Release.target["canary"]["commit"].astext == PublishRequest.commit),
            )
            .where(PublishRequest.namespace == namespace, PublishRequest.service == service)
            .order_by(PublishRequest.created_at.desc())
            .limit(20)
        )
        return [
            {
                "id": item.id,
                "actor": item.actor,
                "image": item.image,
                "commit": item.commit,
                "created_at": item.created_at,
                "applied": item.applied_at is not None,
                "release_id": release,
            }
            for item, release in rows
        ]

    return router


def read(argo):
    try:
        rollout = argo.kube.get(argo.target.rollout)
        return rollout, argo.read(rollout)
    except (TargetMissing, KeyError, ValueError, StopIteration) as error:
        raise DependencyUnavailable("暂时无法核对发布对象或流量路由。") from error


def blocked(rollout, stage):
    if rollout["spec"].get("paused"):
        return "该 Rollout 已手动暂停。"
    if not stage or stage.weight != 0 or not (stage.complete or stage.aborted):
        return "请等待当前灰度完成，或中止灰度并等流量回到稳定版。"
    return None


def apply(argo, saved):
    rollout, stage = read(argo)
    metadata = rollout["metadata"]
    template = rollout["spec"]["template"]
    annotations = template.get("metadata", {}).get("annotations") or {}
    containers = template["spec"]["containers"]
    index = next(
        (i for i, item in enumerate(containers) if item["name"] == argo.target.container), None
    )
    if index is None or metadata["uid"] != saved.uid:
        raise Conflict("发布目标已变化，请重新预览。")
    current = containers[index]
    if (
        annotations.get(REQUEST_ANNOTATION) == str(saved.id)
        and current["image"] == saved.image
        and annotations.get(COMMIT_ANNOTATION) == saved.commit
    ):
        return
    if metadata["generation"] != saved.generation:
        raise Conflict("Rollout 已更新，请重新预览。")
    reason = blocked(rollout, stage)
    if reason:
        raise Conflict(reason)
    if "@sha256:" not in saved.image and current.get("imagePullPolicy") != "Never":
        raise HTTPException(422, "请选择带 SHA-256 摘要的镜像。")
    if current["image"] == saved.image:
        raise Conflict("当前发布模板已使用所选镜像，请选择其他版本。")
    annotations = {
        **annotations,
        REQUEST_ANNOTATION: str(saved.id),
        COMMIT_ANNOTATION: saved.commit,
    }
    annotations.pop("preflight.io/payment-timeout-ms", None)
    operations = [
        {
            "op": "replace",
            "path": "/metadata/resourceVersion",
            "value": metadata["resourceVersion"],
        },
        {
            "op": "replace",
            "path": f"/spec/template/spec/containers/{index}/image",
            "value": saved.image,
        },
        {"op": "add", "path": "/spec/template/metadata/annotations", "value": annotations},
    ]
    try:
        argo.kube.request(
            "PATCH",
            argo.target.rollout.path,
            json=operations,
            headers={"Content-Type": "application/json-patch+json"},
        )
    except PatchConflict as error:
        raise Conflict("Rollout 正在更新，请重试。") from error
