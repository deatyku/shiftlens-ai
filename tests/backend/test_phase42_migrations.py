import os
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, make_url, text

from backend.app import persistence
from backend.app.imports import load_shift
from backend.app.main import app


@pytest.fixture
def migration_database(monkeypatch):
    address = os.environ.get("POSTGRES_TEST_URL")
    if not address:
        pytest.skip("POSTGRES_TEST_URL must refer to local PostgreSQL")
    url = make_url(address)
    assert url.get_backend_name() == "postgresql" and url.host in {"localhost", "127.0.0.1", "::1"}
    schema = f"phase42_migration_{uuid4().hex}"
    admin = create_engine(url, hide_parameters=True)
    isolated_url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(isolated_url, hide_parameters=True)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    monkeypatch.setenv("DATABASE_URL", isolated_url.render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        persistence.engine_from_env().dispose()
        persistence._engine.cache_clear()
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def upgrade(engine, revision):
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, revision)


def check_head(engine):
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0005_history_read_grants"
        assert connection.scalar(text("SELECT count(*) FROM analysis_requests")) == 0


def test_clean_database_migrates_all_revisions_and_becomes_ready(migration_database):
    engine = migration_database
    with TestClient(app) as client:
        assert client.get("/readyz").status_code == 503
        upgrade(engine, "head")
        response = client.get("/readyz")
        assert response.status_code == 200
        assert response.json() == {"status": "ready"}
    check_head(engine)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM source_files")) == 0
        assert connection.scalar(text("SELECT count(*) FROM stop_decisions")) == 0


def test_phase3_upgrade_keeps_original_sources_and_master_history(migration_database):
    csv_dir = os.environ.get("S01_CSV_DIR")
    if not csv_dir:
        pytest.skip("S01_CSV_DIR must refer to the participant S01 CSVs")
    bundle = load_shift(Path(csv_dir))
    engine = migration_database
    upgrade(engine, "0001_phase3")
    actor = {"id": uuid4(), "roles": ["MAINTAINER", "MASTER"]}
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0001_phase3"
        assert connection.scalar(text("SELECT to_regclass('analysis_requests')")) is None
        connection.execute(text(
            "INSERT INTO actors (id,label,roles) VALUES (:id,'migration-test',:roles)"
        ), actor)
    imported, created = persistence.store_import(engine, bundle, actor["id"])
    assert created
    shift_id = UUID(imported["shift_id"])
    event = UUID(persistence.read_stops(engine, shift_id, actor)[0]["event_id"])
    persistence.write_decision(engine, event, actor, "OTHER", "Первое решение", 0)
    persistence.write_decision(engine, event, actor, "CHANGEOVER", "Исправленная категория", 1)
    shift_before = persistence.read_shift(engine, shift_id, actor)
    stop_before = persistence.read_stop(engine, event, actor)
    history_sql = text(
        "SELECT version,category,comment,actor_id,decided_at FROM stop_decisions "
        "WHERE event_id=:event ORDER BY version"
    )
    with engine.connect() as connection:
        history_before = connection.execute(history_sql, {"event": event}).all()
    assert [(row.version, row.category) for row in history_before] == [(1, "OTHER"), (2, "CHANGEOVER")]
    assert stop_before["current_decision"]["version"] == 2

    with TestClient(app) as client:
        before = client.get("/readyz")
        assert before.status_code == 503
        assert before.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        upgrade(engine, "head")
        assert client.get("/readyz").status_code == 200

    check_head(engine)
    assert persistence.read_shift(engine, shift_id, actor) == shift_before
    assert persistence.read_stop(engine, event, actor) == stop_before
    with engine.connect() as connection:
        assert connection.execute(history_sql, {"event": event}).all() == history_before
        source_rows = connection.execute(text(
            "SELECT filename,sha256,content FROM source_files WHERE import_id=:id"
        ), {"id": imported["import_id"]})
        assert {row.filename: (row.sha256, row.content) for row in source_rows} == {
            name: (source.sha256, source.content) for name, source in bundle.source_files.items()
        }
