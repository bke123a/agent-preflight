import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from preflight.live.provenance import SourceEvidence

COMMIT_LIMIT = 12
FILE_LIMIT = 50
SHA = re.compile(r"[0-9a-fA-F]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GITHUB_API = "https://api.github.com"
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@[^\n]*", re.MULTILINE)
DIFF_BUDGET = 8_000
DIFF_LIMIT = 8
CODE_SUFFIXES = {
    ".py",
    ".java",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".cs",
    ".kt",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".c",
    ".cpp",
    ".sql",
}


@dataclass(frozen=True)
class DiffEvidence:
    filename: str
    reference: str
    patch: str


class Commit(BaseModel):
    sha: str
    title: str


class PullRequest(BaseModel):
    number: int = Field(gt=0)
    title: str


class ChangedFile(BaseModel):
    filename: str
    status: str
    previous_filename: str | None = None
    additions: int = Field(ge=0)
    deletions: int = Field(ge=0)


class GitComparison(BaseModel):
    state: Literal["ready", "partial", "unavailable", "missing", "identical"]
    repository: str
    base: str
    head: str
    relation: str | None = None
    total_commits: int = Field(default=0, ge=0)
    commits: list[Commit] = Field(default_factory=list)
    pulls: list[PullRequest] = Field(default_factory=list)
    files: list[ChangedFile] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    provenance: SourceEvidence | None = None


class GitHub:
    def __init__(self, token: str = "", timeout: float = 3) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Agent-Preflight",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.client = httpx.Client(base_url=GITHUB_API, headers=headers, timeout=timeout)

    def close(self) -> None:
        self.client.close()

    def request(self, path: str, **params):
        response = self.client.get(path, params=params)
        response.raise_for_status()
        return response.json()

    def associated_pulls(self, path: str, commit: Commit) -> list[PullRequest] | None:
        try:
            items = self.request(f"{path}/commits/{commit.sha}/pulls", per_page=10)
            return [PullRequest.model_validate(item) for item in items]
        except (httpx.HTTPError, ValueError, TypeError):
            return None

    def diff_evidence(self, comparison: GitComparison) -> list[DiffEvidence]:
        if (
            comparison.state not in {"ready", "partial"}
            or comparison.relation != "ahead"
            or not REPOSITORY.fullmatch(comparison.repository)
            or not all(SHA.fullmatch(sha) for sha in (comparison.base, comparison.head))
        ):
            return []
        path = "/repos/" + quote(comparison.repository, safe="/")
        payload = self.request(f"{path}/compare/{comparison.base}...{comparison.head}", per_page=1)
        if payload.get("status") != "ahead":
            return []
        known_paths = {item.filename for item in comparison.files}
        evidence = []
        remaining = DIFF_BUDGET
        for item in payload["files"][:FILE_LIMIT]:
            filename = item["filename"]
            name = PurePosixPath(filename)
            patch = item.get("patch")
            if (
                filename not in known_paths
                or ".." in name.parts
                or name.is_absolute()
                or name.suffix not in CODE_SUFFIXES
                or item["status"] == "removed"
                or not isinstance(patch, str)
            ):
                continue
            matches = list(HUNK.finditer(patch))
            for index, match in enumerate(matches):
                start, length = int(match[1]), int(match[2] or 1)
                end = matches[index + 1].start() if index + 1 < len(matches) else len(patch)
                hunk = patch[match.start() : end].rstrip()
                if start == 0 or length == 0 or len(hunk) > min(2_000, remaining):
                    continue
                link = (
                    f"https://github.com/{comparison.repository}/blob/{comparison.head}/"
                    f"{quote(filename, safe='/')}#L{start}-L{start + length - 1}"
                )
                evidence.append(DiffEvidence(filename, link, hunk))
                remaining -= len(hunk)
                if len(evidence) == DIFF_LIMIT:
                    return evidence
        return evidence

    def compare(self, target: dict) -> GitComparison:
        repository = target.get("repository", "")
        base = target["stable"].get("commit", "")
        head = target["canary"].get("commit", "")
        comparison = GitComparison(state="missing", repository=repository, base=base, head=head)
        if (
            not REPOSITORY.fullmatch(repository)
            or not SHA.fullmatch(base)
            or not SHA.fullmatch(head)
        ):
            comparison.notes = ["缺少仓库或完整的构建提交记录。"]
            return comparison
        if base.lower() == head.lower():
            comparison.state = "identical"
            comparison.notes = ["两份镜像来自同一次 Git 提交。"]
            return comparison

        path = "/repos/" + "/".join(quote(part, safe="") for part in repository.split("/"))
        try:
            payload = self.request(f"{path}/compare/{base}...{head}", per_page=COMMIT_LIMIT)
            relation = payload["status"]
            total = payload["total_commits"]
            if not isinstance(relation, str) or not isinstance(total, int) or total < 0:
                raise ValueError("Invalid comparison metadata")
            comparison.relation = relation
            comparison.total_commits = total
            commits = [
                Commit(sha=item["sha"], title=item["commit"]["message"].split("\n", 1)[0])
                for item in payload["commits"]
                if SHA.fullmatch(item["sha"])
            ]
            comparison.commits = commits[:COMMIT_LIMIT]
            comparison.files = [
                ChangedFile.model_validate(item) for item in payload["files"][:FILE_LIMIT]
            ]
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            reason = (
                "GitHub API 限流或权限不足。"
                if status in (403, 429)
                else "GitHub 中无法读取这个仓库或提交。"
                if status in (401, 404)
                else "GitHub 暂时无法返回两版差异。"
            )
            return comparison.model_copy(update={"state": "unavailable", "notes": [reason]})
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            return comparison.model_copy(
                update={
                    "state": "unavailable",
                    "notes": ["GitHub 暂时无法返回两版差异。"],
                }
            )

        comparison.state = "ready"
        if comparison.total_commits > len(comparison.commits) or len(payload["files"]) > FILE_LIMIT:
            comparison.state = "partial"
            comparison.notes.append(f"快照最多保存 {COMMIT_LIMIT} 个提交和 {FILE_LIMIT} 个文件。")
        if comparison.relation in {"behind", "diverged"}:
            comparison.notes.append("提交历史存在回退或分叉，文件列表采用 GitHub 比较结果。")

        if comparison.commits:
            # Bound remote lookups to one concurrent batch per observation. GitHub's endpoint
            # can return PRs associated with a commit even when a PR was merged separately.
            with ThreadPoolExecutor(max_workers=COMMIT_LIMIT) as pool:
                associated = list(
                    pool.map(
                        lambda commit: self.associated_pulls(path, commit),
                        comparison.commits,
                    )
                )
            unique = {}
            for group in associated:
                for pull in group or []:
                    unique.setdefault(pull.number, pull)
            comparison.pulls = list(unique.values())
            if any(group is None or len(group) == 10 for group in associated):
                comparison.state = "partial"
                comparison.notes.append("部分关联 PR 未能完整读取。")

        return comparison
