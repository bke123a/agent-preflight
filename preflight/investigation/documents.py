"""Parse incident reports into evidence sections with stable line references."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from preflight.investigation.contracts import Signal

DOCUMENT_ID = r"^[a-z0-9][a-z0-9_-]{0,79}$"
REVISION = r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}$"
SECTIONS = {
    "Symptoms": "symptoms",
    "Root cause": "cause",
    "Verification": "verification",
    "Resolution": "resolution",
}


class IncidentMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str = Field(pattern=DOCUMENT_ID)
    version: str = Field(pattern=REVISION)
    service: str = Field(pattern=DOCUMENT_ID)
    title: str = Field(min_length=1, max_length=160)
    available_at: AwareDatetime
    expires_at: AwareDatetime | None = None
    signals: list[Signal] = Field(min_length=1, max_length=12)
    dependencies: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def check_metadata(self):
        if self.expires_at is not None and self.expires_at <= self.available_at:
            raise ValueError("expires_at must be after available_at")
        if any(not re.fullmatch(DOCUMENT_ID, dependency) for dependency in self.dependencies):
            raise ValueError("dependencies must be stable identifiers")
        return self


@dataclass(frozen=True)
class Section:
    kind: str
    body: str
    start_line: int
    end_line: int


@dataclass(frozen=True)
class IncidentDocument:
    metadata: IncidentMetadata
    sections: tuple[Section, ...]
    markdown: str

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.markdown.encode("utf-8")).hexdigest()


def parse_document(markdown: str) -> IncidentDocument:
    markdown = markdown.replace("\r\n", "\n").replace("\r", "\n").rstrip() + "\n"
    if len(markdown) > 50_000:
        raise ValueError("Incident report exceeds 50,000 characters")
    lines = markdown.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("Incident report requires YAML front matter")
    try:
        header_end = lines.index("---", 1)
        metadata = IncidentMetadata.model_validate(yaml.safe_load("\n".join(lines[1:header_end])))
    except (ValueError, yaml.YAMLError) as error:
        raise ValueError(f"Invalid incident metadata: {error}") from error

    headings = [
        (index, line[3:].strip())
        for index, line in enumerate(lines[header_end + 1 :], start=header_end + 1)
        if line.startswith("## ")
    ]
    if set(heading for _, heading in headings) != SECTIONS.keys() or len(headings) != len(SECTIONS):
        raise ValueError("Expected one Symptoms, Root cause, Verification, and Resolution section")
    sections = []
    boundaries = [index for index, _ in headings[1:]] + [len(lines)]
    for (index, heading), end in zip(headings, boundaries, strict=True):
        start = index + 1
        while start < end and not lines[start].strip():
            start += 1
        while end > start and not lines[end - 1].strip():
            end -= 1
        if start == end:
            raise ValueError(f"Section {heading} is empty")
        sections.append(Section(SECTIONS[heading], "\n".join(lines[start:end]), start + 1, end))
    return IncidentDocument(metadata, tuple(sections), markdown)


def available_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Supply an ISO-8601 time with timezone, e.g. 2026-11-30T00:00:00Z")
    return parsed
