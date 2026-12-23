from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from shopitnear.config import Settings
from shopitnear.main import create_app
from shopitnear.setup import seed_demo

ROOT = Path(__file__).resolve().parents[1]
INVITE = "test-household-invite"
COUNTER_PASSWORD = "local-test-password"


@dataclass
class Clock:
    now: datetime = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, *, minutes: int) -> None:
        self.now += timedelta(minutes=minutes)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def database():
    url = make_url(Settings().database_url)
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.fail("Integration tests require a localhost PostgreSQL server.")
    name = f"shopitnear_test_{uuid4().hex}"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
        try:
            test_url = url.set(database=name).render_as_string(hide_password=False)
            migration = Config(str(ROOT / "alembic.ini"))
            migration.attributes["database_url"] = test_url
            command.upgrade(migration, "head")
            yield test_url, migration
        finally:
            with admin.connect() as conn:
                conn.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
    finally:
        admin.dispose()


@pytest.fixture
def app(database, clock):
    settings = Settings(
        _env_file=None,
        database_url=database[0],
        session_secret="shopitnear-integration-tests-local-secret",
    )
    application = create_app(settings, clock)
    with application.state.sessions.begin() as db:
        seed_demo(db, token=INVITE, password=COUNTER_PASSWORD, now=clock(), window_minutes=15)
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client
