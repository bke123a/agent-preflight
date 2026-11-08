"""Rank versioned incident sections using PostgreSQL full text and pgvector."""

import hashlib
import re
from collections import defaultdict
from typing import Literal

from sqlalchemy import text

DIMENSIONS = 128
SearchMode = Literal["lexical", "vector", "hybrid_baseline", "hybrid"]
CANDIDATE_LIMIT = 30

# Latin identifiers are kept whole and Chinese text contributes overlapping bigrams.
TOKEN = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")
CJK = "\u3400"

# Explicit domain vocabulary keeps expansion reproducible and independent of a model.
INCIDENT_TERMS = (
    ("payment timeout", "payment_timeout", "支付超时"),
    ("payment gateway", "payment-provider", "支付渠道"),
    ("cold cache", "cache miss", "缓存冷启动", "缓存命中率"),
    ("connection pool", "pool exhaustion", "连接池耗尽", "连接池"),
    ("rate limit", "throttling", "请求限流", "限流"),
    ("schema migration", "missing column", "数据库迁移", "字段不存在"),
    ("retry storm", "重试风暴"),
    ("inventory reservation", "库存预留"),
)


def tokens(value: str) -> list[str]:
    words = []
    for term in TOKEN.findall(value.casefold()):
        if term[0] >= CJK and len(term) > 1:
            words.extend(term[index : index + 2] for index in range(len(term) - 1))
        else:
            words.append(term)
    return words


def query_terms(signals: list[str], query: str, *, expand: bool = False) -> list[str]:
    value = (" ".join(signals) + " " + query).casefold()
    expanded = []
    if expand:
        for group in INCIDENT_TERMS:
            if any(
                re.search(rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])", value) for term in group
            ):
                expanded.extend(tokens(" ".join(group)))
    original = list(dict.fromkeys(tokens(value)))
    return list(dict.fromkeys([*original[:48], *expanded, *original[48:]]))[:64]


def vector(terms: list[str]) -> str:
    values = [0] * DIMENSIONS
    for term in terms:
        digest = hashlib.blake2b(term.encode(), digest_size=8).digest()
        values[int.from_bytes(digest, "big") % DIMENSIONS] += 1
    return "[" + ",".join(map(str, values)) + "]"


ELIGIBLE = """
SELECT DISTINCT ON (source) source, version, service, dependencies, expires_at, deleted_at
FROM incident_documents
WHERE available_at <= :as_of
  AND (scope = '' OR scope = :scope)
ORDER BY source, available_at DESC, version DESC
"""

CANDIDATES = """
WITH latest AS ({eligible})
SELECT chunk.source, chunk.version, chunk.kind, chunk.start_line, chunk.end_line,
       chunk.body, report.service, report.title
FROM latest
JOIN incident_documents report USING (source, version)
JOIN incident_sections chunk USING (source, version)
WHERE (latest.expires_at IS NULL OR latest.expires_at > :as_of)
  AND latest.deleted_at IS NULL
  AND (latest.service = :service OR latest.dependencies && CAST(:dependencies AS text[]))
  AND {match}
ORDER BY {rank}, chunk.source, chunk.start_line
LIMIT :limit
"""

LEXICAL = text(
    CANDIDATES.format(
        eligible=ELIGIBLE,
        match="chunk.terms @@ to_tsquery('simple', :keywords)",
        rank="ts_rank(chunk.terms, to_tsquery('simple', :keywords)) DESC",
    )
)
VECTOR = text(
    CANDIDATES.format(
        eligible=ELIGIBLE,
        match="chunk.embedding <=> CAST(:embedding AS vector) < 0.85",
        rank="chunk.embedding <=> CAST(:embedding AS vector)",
    )
)

GROUNDED_VECTOR = text(
    CANDIDATES.format(
        eligible=ELIGIBLE,
        match="chunk.terms @@ to_tsquery('simple', :keywords) "
        "AND chunk.embedding <=> CAST(:embedding AS vector) < 0.85",
        rank="chunk.embedding <=> CAST(:embedding AS vector)",
    )
)


def fuse(groups: list[list[dict]], service: str, top_k: int) -> list[dict]:
    rows = {}
    scores = defaultdict(float)
    for group in groups:
        for rank, row in enumerate(group, start=1):
            identifier = (row["source"], row["version"], row["kind"])
            rows[identifier] = row
            scores[identifier] += 1 / (60 + rank)

    found = []
    seen = set()
    ordered = sorted(
        rows,
        key=lambda key: (-(scores[key] + (0.001 if rows[key]["service"] == service else 0)), key),
    )
    for key in ordered:
        source = key[0]
        if source in seen:
            continue
        seen.add(source)
        found.append(rows[key])
        if len(found) == top_k:
            break
    return found
