
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from backend.app import persistence
from backend.app.history_access import APPROVED_BUNDLES
from backend.app.imports import load_history, load_shift
from scripts import manage_history_access as admin
from test_phase42_migrations import migration_database, upgrade


def snapshot(engine, tables):
    with engine.connect() as connection:
        return {table: connection.execute(text(f"SELECT * FROM {table} ORDER BY 1,2")).all()
                for table in tables}


def test_0005_keeps_originals_decision_versions_and_quota(migration_database, bundle_paths):
    engine = migration_database
    basic, history = bundle_paths
    assert {basic.bundle_sha256, history.bundle_sha256} == APPROVED_BUNDLES
    upgrade(engine, "0004_groq_quota")
    actor = {"id": uuid4(), "roles": ["MASTER", "MAINTAINER"]}
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO actors(id,label,roles) VALUES(:id,'test',:roles)"), actor)
        connection.execute(text("""
            INSERT INTO access_tokens(id,actor_id,token_sha256,issued_at,expires_at)
            VALUES(:id,:actor,:digest,now(),now()+interval '1 hour')
        """), {"id": uuid4(), "actor": actor["id"], "digest": "d" * 64})
        connection.execute(text("""
            INSERT INTO groq_quota_reconciliations
                (operator,quota_window,confirmed_rpm,remaining_requests,remaining_tokens,reference)
            VALUES ('synthetic-operation','test-window',5,20,10000,'local migration fixture')
        """))
        connection.execute(text("""
            INSERT INTO groq_quota_attempts
                (id,quota_window,reserved_tokens,state,dispatched_at,finished_at,blocked)
            VALUES (:id,'test-window',100,'UNKNOWN',now(),now(),true)
        """), {"id": uuid4()})
    imported, _ = persistence.store_import(engine, basic, actor["id"])
    persistence.store_history_import(engine, history, actor["id"])
    event = UUID(persistence.read_stops(engine, UUID(imported["shift_id"]), actor)[0]["event_id"])
    persistence.write_decision(engine, event, actor, "OTHER", "v1", 0)
    persistence.write_decision(engine, event, actor, "CHANGEOVER", "v2", 1)
    tables = ("actors", "access_tokens", "imports", "source_files", "history_import_files", "history_import_shifts",
              "stop_events", "stop_decisions", "groq_quota_attempts", "groq_quota_reconciliations")
    original = snapshot(engine, tables)
    assert len(original["source_files"]) == 70
    assert len(original["history_import_files"]) == 7
    assert len(original["stop_decisions"]) == 2
    upgrade(engine, "0005_history_read_grants")
    assert snapshot(engine, tables) == original
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0005_history_read_grants"
        assert connection.scalar(text("SELECT count(*) FROM history_read_grants")) == 0


@pytest.fixture
def bundle_paths():
    return load_shift(Path(os.environ["S01_CSV_DIR"])), load_history(Path(os.environ["HISTORY_CSV_DIR"]))


def test_local_admin_can_issue_scope_revoke_and_use_distinct_master(migration_database, monkeypatch):
    engine = migration_database
    upgrade(engine, "0005_history_read_grants")
    approved = sorted(APPROVED_BUNDLES)
    monkeypatch.setenv("SHIFTLENS_HISTORY_READ_BUNDLE_SHA256", approved[0])
    now = datetime.now(timezone.utc)
    expiration = now + timedelta(hours=1)
    reader = "synthetic_" + uuid4().hex + "_1"
    master = "synthetic_" + uuid4().hex + "_2"
    future = "synthetic_" + uuid4().hex + "_3"
    with engine.begin() as connection:
        reader_id = admin.issue(connection, "HISTORY_READER", "reader", now, expiration, reader)
        master_id = admin.issue(connection, "MASTER", "master", now, expiration, master)
        admin.issue(connection, "OPERATOR", "future", now + timedelta(minutes=10), expiration, future)
        assert reader_id != master_id
        for digest, expires in ((approved[1], expiration), (approved[0], expiration + timedelta(seconds=1))):
            with pytest.raises(ValueError):
                admin.grant(connection, reader_id, digest, expires)
        admin.grant(connection, reader_id, approved[0], expiration)
        assert connection.scalar(text("SELECT count(*) FROM history_read_grants")) == 1
        assert admin.revoke(connection, reader_id, approved[0])
        assert not admin.revoke(connection, reader_id, approved[0])
    assert persistence.lookup_actor(engine, reader)["roles"] == ["HISTORY_READER"]
    assert persistence.lookup_actor(engine, master)["roles"] == ["MASTER"]
    assert persistence.lookup_actor(engine, future) is None
    with engine.begin() as connection:
        assert admin.revoke(connection, reader_id)
        with pytest.raises(ValueError):
            admin.grant(connection, reader_id, approved[0], expiration)
    assert persistence.lookup_actor(engine, reader) is None
