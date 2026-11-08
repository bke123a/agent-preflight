from datetime import UTC, datetime
from importlib.resources import files

from opentelemetry import trace
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from preflight.investigation.documents import IncidentDocument, parse_document
from preflight.investigation.search import (
    CANDIDATE_LIMIT,
    DIMENSIONS,
    GROUNDED_VECTOR,
    LEXICAL,
    VECTOR,
    SearchMode,
    fuse,
    query_terms,
    tokens,
    vector,
)

DOCUMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS incident_documents (
    source text NOT NULL,
    version text NOT NULL,
    service text NOT NULL,
    title text NOT NULL,
    available_at timestamptz NOT NULL,
    expires_at timestamptz,
    dependencies text[] NOT NULL,
    markdown text NOT NULL,
    digest text NOT NULL,
    scope text NOT NULL DEFAULT '',
    PRIMARY KEY (source, version)
)
"""

SECTION_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS incident_sections (
    source text NOT NULL,
    version text NOT NULL,
    kind text NOT NULL,
    start_line integer NOT NULL,
    end_line integer NOT NULL,
    body text NOT NULL,
    terms tsvector NOT NULL,
    embedding vector({DIMENSIONS}) NOT NULL,
    PRIMARY KEY (source, version, kind),
    FOREIGN KEY (source, version) REFERENCES incident_documents(source, version)
)
"""


class RevisionConflict(ValueError):
    pass


class IncidentMemory:
    def __init__(self, sessions) -> None:
        self.sessions = sessions

    def setup(self, *, seed: bool = True) -> None:
        with self.sessions.begin() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(43290718)"))
            db.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            db.execute(text(DOCUMENT_SCHEMA))
            db.execute(
                text(
                    "ALTER TABLE incident_documents ADD COLUMN IF NOT EXISTS "
                    "scope text NOT NULL DEFAULT ''"
                )
            )
            db.execute(
                text(
                    "ALTER TABLE incident_documents "
                    "ADD COLUMN IF NOT EXISTS deleted_at timestamptz, "
                    "ADD COLUMN IF NOT EXISTS deleted_by text"
                )
            )
            db.execute(text(SECTION_SCHEMA))
            db.execute(
                text("""
                CREATE TABLE IF NOT EXISTS incident_reviews (
                    release_id uuid NOT NULL,
                    revision integer NOT NULL,
                    author text NOT NULL,
                    draft jsonb NOT NULL,
                    submitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                    reviewer text,
                    published_at timestamptz,
                    PRIMARY KEY (release_id, revision)
                )
            """)
            )
            db.execute(
                text("""
                CREATE INDEX IF NOT EXISTS ix_incident_section_terms
                ON incident_sections USING gin(terms)
            """)
            )
            db.execute(
                text("""
                CREATE INDEX IF NOT EXISTS ix_incident_document_cutoff
                ON incident_documents (source, available_at DESC, version DESC)
            """)
            )
        if seed:
            corpus = files("preflight.investigation").joinpath("corpus")
            self.import_documents(
                [
                    parse_document(path.read_text(encoding="utf-8"))
                    for path in sorted(corpus.iterdir(), key=lambda entry: entry.name)
                    if path.name.endswith(".md")
                ]
            )

    def import_documents(self, documents: list[IncidentDocument]) -> int:
        with self.sessions.begin() as db:
            return sum(
                self.store(db, doc)
                for doc in sorted(
                    documents, key=lambda doc: (doc.metadata.source, doc.metadata.version)
                )
            )

    def store(self, db: Session, doc: IncidentDocument, scope: str = "") -> bool:
        meta = doc.metadata.model_dump(exclude={"signals"})
        params = {**meta, "markdown": doc.markdown, "digest": doc.digest, "scope": scope}
        stored = db.execute(
            text("""
            INSERT INTO incident_documents
                (source, version, service, title, available_at, expires_at,
                 dependencies, markdown, digest, scope)
            VALUES
                (:source, :version, :service, :title, :available_at, :expires_at,
                 :dependencies, :markdown, :digest, :scope)
            ON CONFLICT (source, version) DO NOTHING
            RETURNING source
        """),
            params,
        ).scalar()
        if stored is None:
            existing = db.execute(
                text("""
                SELECT digest, scope FROM incident_documents
                WHERE source = :source AND version = :version
            """),
                meta,
            ).one()
            if existing != (doc.digest, scope):
                raise RevisionConflict(
                    f"{doc.metadata.source}@{doc.metadata.version} already exists "
                    "with different content. Import a new version."
                )
            return False

        for section in doc.sections:
            terms = [
                *doc.metadata.signals,
                *tokens(f"{doc.metadata.title} {section.body}"),
            ]
            db.execute(
                text("""
                INSERT INTO incident_sections
                    (source, version, kind, start_line, end_line, body, terms, embedding)
                VALUES
                    (:source, :version, :kind, :start_line, :end_line, :body,
                     to_tsvector('simple', :terms), CAST(:embedding AS vector))
            """),
                {
                    "source": doc.metadata.source,
                    "version": doc.metadata.version,
                    "kind": section.kind,
                    "start_line": section.start_line,
                    "end_line": section.end_line,
                    "body": section.body,
                    "terms": " ".join(terms),
                    "embedding": vector(terms),
                },
            )
        return True

    def get(self, source: str, version: str, scope: str | None = None) -> str | None:
        with self.sessions() as db:
            return db.execute(
                text("""
                 SELECT markdown FROM incident_documents
                 WHERE source = :source AND version = :version
                   AND (CAST(:scope AS text) IS NULL OR scope = '' OR scope = :scope)
            """),
                {"source": source, "version": version, "scope": scope},
            ).scalar_one_or_none()

    def find(
        self,
        service: str,
        signals: list[str],
        *,
        as_of: datetime | None = None,
        dependencies: list[str] | None = None,
        query: str = "",
        mode: SearchMode = "hybrid",
        top_k: int = 3,
        scope: str = "",
        diagnostics: dict | None = None,
    ) -> list[dict]:
        if mode not in {"lexical", "vector", "hybrid_baseline", "hybrid"} or not 1 <= top_k <= 10:
            raise ValueError("Unsupported retrieval configuration")
        if as_of is not None and as_of.utcoffset() is None:
            raise ValueError("Search cutoff must include a timezone")
        terms = query_terms(signals, query, expand=mode == "hybrid")
        if not terms:
            return []
        params = {
            "service": service,
            "scope": scope,
            "as_of": as_of or datetime.now(UTC),
            "dependencies": dependencies or [],
            "keywords": " | ".join(terms),
            "embedding": vector(terms),
            "limit": CANDIDATE_LIMIT,
        }
        statements = {
            "lexical": (LEXICAL,),
            "vector": (VECTOR,),
            "hybrid_baseline": (LEXICAL, VECTOR),
            "hybrid": (LEXICAL, GROUNDED_VECTOR),
        }[mode]
        tracer = trace.get_tracer(__name__)
        with self.sessions() as db, tracer.start_as_current_span("knowledge.retrieve") as span:
            db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            groups = []
            for statement in statements:
                try:
                    with db.begin_nested():
                        groups.append(
                            [dict(row) for row in db.execute(statement, params).mappings()]
                        )
                except DBAPIError as error:
                    if statement is LEXICAL or mode == "vector" or error.connection_invalidated:
                        raise
                    span.set_attribute("preflight.knowledge_degraded", True)
                    if diagnostics is not None:
                        diagnostics["mode"] = "lexical_fallback"
            selected = fuse(groups, service, top_k)
            for hit in selected:
                hit["probe"] = db.execute(
                    text("""
                    SELECT body FROM incident_sections
                    WHERE source = :source AND version = :version AND kind = 'verification'
                """),
                    hit,
                ).scalar_one()
            span.set_attribute("preflight.knowledge_hits", len(selected))
        return selected
