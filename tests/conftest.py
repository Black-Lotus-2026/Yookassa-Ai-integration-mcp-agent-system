import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.db import make_sessions
from app.main import create_app
from app.seed import seed


@pytest.fixture
def database_url(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    postgres_url = os.environ.get("TEST_DATABASE_URL")
    if postgres_url:
        schema = f"test_{uuid4().hex}"
        engine = create_engine(postgres_url)
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        url = make_url(postgres_url).update_query_dict({"options": f"-csearch_path={schema}"})
        database_url = url.render_as_string(hide_password=False)
    else:
        database_url = f"sqlite:///{tmp_path / 'test.sqlite'}"

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setenv("NEURALDEEP_API_KEY", "")
    monkeypatch.setenv("DEMO_PASSWORD", "demo-operations")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    try:
        command.upgrade(Config(root / "alembic.ini"), "head")
        yield database_url
    finally:
        if postgres_url:
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            engine.dispose()


@pytest.fixture
def demo(database_url):
    settings = Settings(_env_file=None, database_url=database_url)
    sessions = make_sessions(database_url)
    seed(sessions, settings)
    app = create_app(settings, sessions=sessions)
    try:
        yield app, sessions, settings
    finally:
        sessions.kw["bind"].dispose()


def signed_in(app, username="operator", organization="studio", password="demo-operations"):
    client = TestClient(app)
    response = client.post(
        "/api/v1/session", json=dict(username=username, organization=organization, password=password)
    )
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client
