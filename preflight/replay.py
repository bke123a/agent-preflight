from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from preflight.domain import ActionKind
from preflight.models import ReplayReceipt, ReplayRollout
from preflight.scenarios import next_weight


@dataclass(frozen=True)
class Command:
    id: UUID
    release_id: UUID
    kind: ActionKind
    revision: str
    generation: int
    weight: int
    binding: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Applied:
    generation: int
    weight: int
    binding: dict = field(default_factory=dict)


class RolloutChanged(Exception):
    pass


class ReplayPublisher:
    """Models a publisher with a transaction independent of the control plane."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def receipt(self, command: Command) -> Applied | None:
        with self.sessions() as db:
            receipt = db.get(ReplayReceipt, command.id)
            return Applied(receipt.generation, receipt.weight) if receipt else None

    def apply(self, command: Command) -> Applied:
        with self.sessions.begin() as db:
            rollout = db.scalar(
                select(ReplayRollout)
                .where(ReplayRollout.release_id == command.release_id)
                .with_for_update()
            )
            receipt = db.get(ReplayReceipt, command.id)
            if receipt:
                return Applied(receipt.generation, receipt.weight)
            if rollout is None or (rollout.revision, rollout.generation, rollout.weight) != (
                command.revision,
                command.generation,
                command.weight,
            ):
                raise RolloutChanged("回放发布的版本或阶段已改变。")

            rollout.weight = 0 if command.kind == ActionKind.ABORT else next_weight(rollout.weight)
            rollout.generation += 1
            db.add(
                ReplayReceipt(
                    action_id=command.id,
                    release_id=command.release_id,
                    generation=rollout.generation,
                    weight=rollout.weight,
                )
            )
            return Applied(rollout.generation, rollout.weight)
