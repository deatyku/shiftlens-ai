import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from backend.app import persistence
from backend.app.imports import load_shift
from test_phase42_migrations import migration_database, upgrade


def test_history_migration_preserves_existing_s01_sources_and_decisions(migration_database):
    directory = os.environ.get("S01_CSV_DIR")
    if not directory:
        pytest.skip("S01_CSV_DIR is required for participant history migration verification")
    bundle = load_shift(Path(directory))
    engine = migration_database
    upgrade(engine, "0002_analysis_requests")
    actor = {"id": uuid4(), "roles": ["MAINTAINER", "MASTER"]}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO actors (id,label,roles) VALUES (:id,'migration-test',:roles)"), actor)
    imported, _ = persistence.store_import(engine, bundle, actor["id"])
    shift_id = UUID(imported["shift_id"])
    event = UUID(persistence.read_stops(engine, shift_id, actor)[0]["event_id"])
    persistence.write_decision(engine, event, actor, "OTHER", "Проверка версии 1", 0)
    persistence.write_decision(engine, event, actor, "CHANGEOVER", "Проверка версии 2", 1)
    shift = persistence.read_shift(engine, shift_id, actor)
    stop = persistence.read_stop(engine, event, actor)
    history_sql = text("SELECT * FROM stop_decisions WHERE event_id=:event ORDER BY version")
    with engine.connect() as conn:
        decisions = conn.execute(history_sql, {"event": event}).all()
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0002_analysis_requests"
        assert conn.scalar(text("SELECT to_regclass('history_import_batches')")) is None

    upgrade(engine, "0003_history_batches")
    assert persistence.read_shift(engine, shift_id, actor) == shift
    assert persistence.read_stop(engine, event, actor) == stop
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0003_history_batches"
        assert conn.scalar(text("SELECT count(*) FROM history_import_batches")) == 0
        assert conn.execute(history_sql, {"event": event}).all() == decisions
        sources = conn.execute(text(
            "SELECT filename,sha256,content,source_kind FROM source_files WHERE import_id=:id"
        ), {"id": imported["import_id"]}).all()
    assert {row.filename: (row.sha256, row.content, row.source_kind) for row in sources} == {
        name: (source.sha256, source.content, "SHIFT_ORIGINAL") for name, source in bundle.source_files.items()
    }
