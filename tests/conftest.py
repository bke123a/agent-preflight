import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url

from preflight.database import connect


@pytest.fixture(scope="session")
def database():
    url = os.getenv("PREFLIGHT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set PREFLIGHT_TEST_DATABASE_URL to run PostgreSQL integration tests")
    if not (make_url(url).database or "").endswith("_test"):
        raise ValueError("Integration tests require an isolated database ending in _test")

    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    sessions = connect(url)
    yield sessions
    sessions.kw["bind"].dispose()


@pytest.fixture
def sessions(database):
    with database.begin() as db:
        db.execute(text("TRUNCATE releases, bootstrap RESTART IDENTITY CASCADE"))
    return database
