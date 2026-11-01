from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preflight.domain import Policy
from preflight.models import PolicyRevision
from preflight.releases import Conflict


def history(namespace: str, service: str):
    return (
        select(PolicyRevision)
        .where(PolicyRevision.namespace == namespace, PolicyRevision.service == service)
        .order_by(PolicyRevision.id.desc())
    )


def active_policy(db: Session, namespace: str, service: str, default: Policy) -> Policy:
    active = db.scalar(history(namespace, service).limit(1))
    return Policy.model_validate(active.policy) if active else default


def publish_policy(
    db: Session, namespace: str, service: str, policy: Policy, default: Policy, actor: str
) -> PolicyRevision:
    db.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"preflight-policy/{namespace}/{service}", 0)
            )
        )
    )
    current = db.scalar(
        history(namespace, service).where(PolicyRevision.policy["version"].astext == policy.version)
    )
    snapshot = policy.model_dump(mode="json")
    if current and current.policy == snapshot:
        return current
    if current or policy.version == default.version:
        raise Conflict("策略版本已存在，请使用新的版本号。")
    row = PolicyRevision(namespace=namespace, service=service, policy=snapshot, actor=actor)
    db.add(row)
    db.flush()
    return row
