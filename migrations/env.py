from alembic import context
from sqlalchemy import create_engine, pool

from preflight.config import Settings
from preflight.models import Base

LANGGRAPH_TABLES = {"checkpoints", "checkpoint_migrations", "checkpoint_blobs", "checkpoint_writes"}
KNOWLEDGE_TABLES = {"incident_documents", "incident_sections", "incident_reviews"}


def include_name(name, type_, _parent_names) -> bool:
    return type_ != "table" or name not in LANGGRAPH_TABLES | KNOWLEDGE_TABLES


def run() -> None:
    url = context.config.attributes.get("database_url") or Settings().database_url
    if context.is_offline_mode():
        context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(url, poolclass=pool.NullPool, connect_args={"connect_timeout": 5})
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=Base.metadata, include_name=include_name
        )
        with context.begin_transaction():
            context.run_migrations()


run()
