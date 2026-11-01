from datetime import UTC, datetime
from importlib.resources import files

from sqlalchemy import text

from preflight.investigation.documents import IncidentDocument, parse_document
from preflight.investigation.search import (
    CANDIDATE_LIMIT,
    DIMENSIONS,
    LEXICAL,
    VECTOR,
    SearchMode,
    fuse,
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
            db.execute(text(SECTION_SCHEMA))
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
        inserted = 0
        with self.sessions.begin() as db:
            for doc in sorted(
                documents, key=lambda doc: (doc.metadata.source, doc.metadata.version)
            ):
                meta = doc.metadata.model_dump(exclude={"signals"})
                params = {**meta, "markdown": doc.markdown, "digest": doc.digest}
                stored = db.execute(
                    text("""
                    INSERT INTO incident_documents
                        (source, version, service, title, available_at, expires_at,
                         dependencies, markdown, digest)
                    VALUES
                        (:source, :version, :service, :title, :available_at, :expires_at,
                         :dependencies, :markdown, :digest)
                    ON CONFLICT (source, version) DO NOTHING
                    RETURNING source
                """),
                    params,
                ).scalar()
                if stored is None:
                    digest = db.execute(
                        text("""
                        SELECT digest FROM incident_documents
                        WHERE source = :source AND version = :version
                    """),
                        meta,
                    ).scalar_one()
                    if digest != doc.digest:
                        raise RevisionConflict(
                            f"{doc.metadata.source}@{doc.metadata.version} already exists "
                            "with different content. Import a new version."
                        )
                    continue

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
                inserted += 1
        return inserted

    def get(self, source: str, version: str) -> str | None:
        with self.sessions() as db:
            return db.execute(
                text("""
                 SELECT markdown FROM incident_documents
                 WHERE source = :source AND version = :version
            """),
                {"source": source, "version": version},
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
    ) -> list[dict]:
        if mode not in {"lexical", "vector", "hybrid"} or not 1 <= top_k <= 10:
            raise ValueError("Unsupported retrieval configuration")
        if as_of is not None and as_of.utcoffset() is None:
            raise ValueError("Search cutoff must include a timezone")
        terms = list(dict.fromkeys(tokens(" ".join(signals) + " " + query)))[:64]
        if not terms:
            return []
        params = {
            "service": service,
            "as_of": as_of or datetime.now(UTC),
            "dependencies": dependencies or [],
            "keywords": " | ".join(terms),
            "embedding": vector(terms),
            "limit": CANDIDATE_LIMIT,
        }
        statements = {
            "lexical": (LEXICAL,),
            "vector": (VECTOR,),
            "hybrid": (LEXICAL, VECTOR),
        }[mode]
        with self.sessions() as db:
            db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            groups = [
                [dict(row) for row in db.execute(statement, params).mappings()]
                for statement in statements
            ]
            selected = fuse(groups, service, top_k)
            for hit in selected:
                hit["probe"] = db.execute(
                    text("""
                    SELECT body FROM incident_sections
                    WHERE source = :source AND version = :version AND kind = 'verification'
                """),
                    hit,
                ).scalar_one()
        return selected
