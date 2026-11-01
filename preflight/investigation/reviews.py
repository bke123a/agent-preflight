from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, text

from preflight.investigation.contracts import Signal
from preflight.investigation.documents import parse_document
from preflight.investigation.memory import IncidentMemory
from preflight.models import Release
from preflight.releases import Conflict, Missing


class IncidentDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=160)
    symptoms: str = Field(min_length=1, max_length=4000)
    cause: str = Field(min_length=1, max_length=4000)
    verification: str = Field(min_length=1, max_length=4000)
    resolution: str = Field(min_length=1, max_length=4000)
    signals: list[Signal] = Field(min_length=1, max_length=4)

    @field_validator("symptoms", "cause", "verification", "resolution")
    @classmethod
    def validate_section(cls, value: str) -> str:
        if any(line.startswith("## ") for line in value.splitlines()):
            raise ValueError("Please use headings below level two in incident sections")
        return value


class IncidentReviews:
    def __init__(self, memory: IncidentMemory) -> None:
        self.memory = memory

    def latest(self, release_id: UUID) -> dict | None:
        with self.memory.sessions() as db:
            row = (
                db.execute(
                    text("""
                    SELECT * FROM incident_reviews WHERE release_id = :id
                    ORDER BY revision DESC LIMIT 1
                """),
                    {"id": release_id},
                )
                .mappings()
                .one_or_none()
            )
            return dict(row) if row else None

    def submit(self, release_id: UUID, draft: IncidentDraft, actor: str) -> dict:
        with self.memory.sessions.begin() as db:
            db.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"preflight-incident/{release_id}", 0)
                    )
                )
            )
            last = (
                db.execute(
                    text("""
                    SELECT * FROM incident_reviews WHERE release_id = :id
                    ORDER BY revision DESC LIMIT 1
                """),
                    {"id": release_id},
                )
                .mappings()
                .one_or_none()
            )
            if last and last["draft"] == draft.model_dump() and last["author"] == actor:
                return dict(last)
            if last and last["published_at"] is None:
                db.execute(
                    text("DELETE FROM incident_reviews WHERE release_id = :id AND revision = :rev"),
                    {"id": release_id, "rev": last["revision"]},
                )
            row = (
                db.execute(
                    text("""
                    INSERT INTO incident_reviews (release_id, revision, author, draft)
                    VALUES (:id, :rev, :actor, CAST(:draft AS jsonb)) RETURNING *
                """),
                    {
                        "id": release_id,
                        "rev": 1 if last is None else last["revision"] + 1,
                        "actor": actor,
                        "draft": draft.model_dump_json(),
                    },
                )
                .mappings()
                .one()
            )
            return dict(row)

    def publish(self, release: Release, revision: int, actor: str) -> dict:
        params = {"id": release.id, "rev": revision, "actor": actor}
        with self.memory.sessions.begin() as db:
            db.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"preflight-incident/{release.id}", 0)
                    )
                )
            )
            review = (
                db.execute(
                    text("""
                    SELECT * FROM incident_reviews WHERE release_id = :id AND revision = :rev
                    FOR UPDATE
                """),
                    params,
                )
                .mappings()
                .one_or_none()
            )
            if review is None:
                raise Missing("事故草稿已更新，请重新查看。")
            if review["published_at"] is not None:
                return dict(review)
            if review["author"] == actor and not actor.startswith("demo:"):
                raise Conflict("事故复核需要由另一位有复核权限的成员完成。")
            published = (
                db.execute(
                    text("""
                    UPDATE incident_reviews SET reviewer = :actor, published_at = clock_timestamp()
                    WHERE release_id = :id AND revision = :rev RETURNING *
                """),
                    params,
                )
                .mappings()
                .one()
            )
            draft = IncidentDraft.model_validate(published["draft"])
            header = yaml.safe_dump(
                {
                    "source": f"release-{release.id}",
                    "version": str(revision),
                    "service": release.service,
                    "title": draft.title,
                    "signals": draft.signals,
                    "available_at": published["published_at"],
                },
                allow_unicode=True,
            )
            body = "\n\n".join(
                f"## {heading}\n\n{getattr(draft, field)}"
                for heading, field in (
                    ("Symptoms", "symptoms"),
                    ("Root cause", "cause"),
                    ("Verification", "verification"),
                    ("Resolution", "resolution"),
                )
            )
            document = parse_document(f"---\n{header}---\n\n{body}")
            self.memory.store(db, document, f"{release.environment}/{release.service}")
            return dict(published)
