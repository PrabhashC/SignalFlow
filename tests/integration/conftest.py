import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from gtm_engine.config import Settings
from gtm_engine.db import build_engine


@pytest.fixture
def database(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip(
            "Set TEST_DATABASE_URL to a PostgreSQL database with CREATE DATABASE permission"
        )
    # Create a new database owned by this test; never truncate an existing database.
    name = "gtm_test_" + uuid4().hex
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
    test_url = make_url(url).set(database=name).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", test_url)
    settings = Settings(_env_file=None, database_url=test_url, retry_base_seconds=0.01)
    engine = build_engine(settings)
    try:
        yield settings, engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
        admin.dispose()


@pytest.fixture
def engine(database):
    command.upgrade(Config("alembic.ini"), "head")
    return database[1]
