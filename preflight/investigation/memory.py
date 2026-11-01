import hashlib
import re
from dataclasses import dataclass

from sqlalchemy import text

DIMENSIONS = 128


@dataclass(frozen=True)
class Incident:
    source: str
    service: str
    title: str
    signals: tuple[str, ...]
    evidence: str
    probe: str


EXAMPLES = (
    Incident(
        "checkout-client-timeout",
        "checkout-api",
        "支付客户端等待时间过短",
        ("canary_errors", "payment_timeout"),
        "历史演练中，新版 504 增多，旧版在同一时间段保持正常。",
        "按版本查看失败请求，验证耗时是否聚集在新的客户端超时点附近。",
    ),
    Incident(
        "checkout-provider-latency",
        "checkout-api",
        "共享支付渠道延迟升高",
        ("canary_errors", "canary_latency", "shared_dependency"),
        "历史演练中，共用支付渠道的新旧版本都变慢，超时更短的版本先失败。",
        "按支付渠道比较同一窗口的新旧版本延迟，核对旧版是否也受影响。",
    ),
    Incident(
        "checkout-cold-cache",
        "checkout-api",
        "新版缓存尚未预热",
        ("canary_latency",),
        "历史演练中，新版延迟上升，随缓存命中率恢复而下降。",
        "对照新旧版缓存命中率和延迟趋势，检查升高是否持续。",
    ),
    Incident(
        "catalog-dependency-latency",
        "catalog-api",
        "商品依赖服务延迟升高",
        ("canary_latency", "shared_dependency"),
        "历史演练中，上游依赖出现延迟，多个业务版本在同一窗口退化。",
        "在同一观察窗口对比关键依赖的耗时和错误率。",
    ),
)


def vector(terms: str) -> str:
    values = [0] * DIMENSIONS
    for token in re.findall(r"[a-z0-9_]+", terms.lower()):
        code = hashlib.blake2b(token.encode(), digest_size=8).digest()
        index = int.from_bytes(code, "big") % DIMENSIONS
        values[index] += 1
    return "[" + ",".join(map(str, values)) + "]"


class IncidentMemory:
    def __init__(self, sessions) -> None:
        self.sessions = sessions

    def setup(self) -> None:
        with self.sessions.begin() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(43290718)"))
            db.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            db.execute(
                text(f"""
                CREATE TABLE IF NOT EXISTS preflight_incidents (
                    source text PRIMARY KEY, service text NOT NULL, title text NOT NULL,
                    body text NOT NULL, probe text NOT NULL, terms tsvector NOT NULL,
                    embedding vector({DIMENSIONS}) NOT NULL, version text NOT NULL
                )
            """)
            )
            db.execute(
                text("""
                CREATE INDEX IF NOT EXISTS ix_preflight_incident_search
                ON preflight_incidents USING gin(terms)
            """)
            )
            for row in EXAMPLES:
                terms = " ".join((row.service.replace("-", "_"), *row.signals))
                db.execute(
                    text("""
                    INSERT INTO preflight_incidents
                      (source, service, title, body, probe, terms, embedding, version)
                    VALUES
                      (:source, :service, :title, :body, :probe,
                       to_tsvector('simple', :terms), CAST(:embedding AS vector), '1')
                    ON CONFLICT (source) DO UPDATE SET
                        title = EXCLUDED.title, body = EXCLUDED.body, probe = EXCLUDED.probe,
                        terms = EXCLUDED.terms, embedding = EXCLUDED.embedding,
                        version = EXCLUDED.version, service = EXCLUDED.service
                """),
                    {
                        "source": row.source,
                        "service": row.service,
                        "title": row.title,
                        "body": row.evidence,
                        "probe": row.probe,
                        "terms": terms,
                        "embedding": vector(terms),
                    },
                )

    def find(self, service: str, signals: list[str]) -> list[dict]:
        if not signals:
            return []
        keyword_query = " | ".join(dict.fromkeys(signals))
        with self.sessions() as db:
            return [
                dict(row)
                for row in db.execute(
                    text("""
                WITH keyword AS (
                    SELECT source, row_number() OVER (
                        ORDER BY ts_rank(terms, to_tsquery('simple', :keywords)) DESC, source
                    ) AS rank
                    FROM preflight_incidents WHERE terms @@ to_tsquery('simple', :keywords)
                    ORDER BY rank LIMIT 8
                ), vector_matches AS (
                    SELECT source, row_number() OVER (
                        ORDER BY embedding <=> CAST(:embedding AS vector), source
                    ) AS rank
                    FROM preflight_incidents WHERE embedding <=> CAST(:embedding AS vector) < 0.8
                    ORDER BY rank LIMIT 8
                )
                SELECT incident.source, incident.title, incident.body, incident.probe,
                       incident.version
                FROM preflight_incidents incident
                LEFT JOIN keyword USING (source)
                LEFT JOIN vector_matches USING (source)
                WHERE keyword.rank IS NOT NULL OR vector_matches.rank IS NOT NULL
                ORDER BY
                    COALESCE(1.0 / (60 + keyword.rank), 0)
                      + COALESCE(1.0 / (60 + vector_matches.rank), 0)
                      + CASE WHEN incident.service = :service THEN 0.005 ELSE 0 END DESC,
                    incident.source
                LIMIT 3
            """),
                    {
                        "service": service,
                        "keywords": keyword_query,
                        "embedding": vector(" ".join([service.replace("-", "_"), *signals])),
                    },
                ).mappings()
            ]
