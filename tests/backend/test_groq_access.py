from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from test_http_import import auth, bundle, db


NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
MODEL = "openai/gpt-oss-20b"
ENV = "SHIFTLENS_GROQ_CLOUD_GRANTS"


def grant(bundle_sha256, **overrides):
    return {
        "bundle_sha256": bundle_sha256, "provider": "groq", "model": MODEL,
        "purpose": "stop-classification", "expires_at": (NOW + timedelta(hours=1)).isoformat(),
        "approved_by": "technical-test-fixture", **overrides,
    }


@pytest.fixture
def visible_stop(db, bundle, monkeypatch):
    from backend.app import persistence
    from backend.app.main import app

    with TestClient(app) as client:
        result = client.post("/api/v1/imports", files=bundle, headers=auth())
    assert result.status_code == 201
    shift = result.json()
    monkeypatch.setenv("PUBLIC_BUNDLE_SHA256", shift["bundle_sha256"])
    monkeypatch.delenv(ENV, raising=False)
    master = persistence.lookup_actor(db, "local-test-master")
    event = persistence.read_stops(db, shift["shift_id"], master)[0]
    return shift, event["event_id"], master


def test_cloud_requires_independent_server_grant_role_scope_and_expiry(db, visible_stop, monkeypatch):
    from backend.app.groq_access import cloud_allowed

    shift, event, master = visible_stop
    digest = shift["bundle_sha256"]

    def check(actor=master, event_id=event, provider="groq", model=MODEL, purpose="stop-classification"):
        with db.connect() as conn:
            return cloud_allowed(conn, event_id, actor, provider, model, purpose, now=NOW)

    assert not check()
    for denied in (
        grant("0" * 64), grant(digest, provider="gemini"), grant(digest, model="other-model"),
        grant(digest, purpose="scoring"), grant(digest, expires_at=NOW.isoformat()),
        grant(digest, expires_at="2026-11-29T01:00:00"), grant(digest, approved_by=" "),
        grant(digest, event_id=event),
    ):
        monkeypatch.setenv(ENV, json.dumps([denied]))
        assert not check()
    monkeypatch.setenv(ENV, json.dumps([grant(digest), {"incomplete": True}]))
    assert not check()
    entry = json.dumps(grant(digest))
    monkeypatch.setenv(ENV, '[{"provider":"duplicate",' + entry[1:] + ']')
    assert not check()
    monkeypatch.setenv(ENV, json.dumps([grant(digest)]))
    assert check()
    assert not check(actor=None) and not check(actor={**master, "roles": ["MAINTAINER"]})
    assert not check(event_id=uuid4())
    assert not check(provider="gemini") and not check(model="other") and not check(purpose="evaluation")
    with db.begin() as conn:
        conn.execute(text("UPDATE actors SET is_active=false WHERE id=:id"), {"id": master["id"]})
    assert not check(), "a previously authenticated actor can lose MASTER before dispatch"


def test_missing_or_inapplicable_cloud_grant_never_reaches_provider(db, visible_stop, monkeypatch):
    from backend.app import analysis

    shift, event, master = visible_stop
    now = datetime.now(timezone.utc)
    key = "synthetic_only_test_key"
    monkeypatch.setattr(analysis, "budget_from_environment", lambda: analysis.Budget(
        key, "test-window", 2, 16_000, now + timedelta(hours=1),
    ))

    def no_dispatch(*_args):
        pytest.fail("Cloud authorization was bypassed")

    entries = [[], [grant("0" * 64, expires_at=(now + timedelta(hours=1)).isoformat())],
               [grant(shift["bundle_sha256"], expires_at=(now - timedelta(seconds=1)).isoformat())]]
    for configured in entries:
        monkeypatch.setenv(ENV, json.dumps(configured))
        actual = analysis.analyze(db, event, master, provider=no_dispatch)
        assert actual["status"] == "PROVIDER_UNAVAILABLE"
        assert actual["input_evidence_ids"] == [] and actual["actual_provider"] is None

    monkeypatch.delenv("PUBLIC_BUNDLE_SHA256")
    monkeypatch.setenv(ENV, json.dumps([grant(shift["bundle_sha256"], expires_at=(now + timedelta(hours=1)).isoformat())]))
    assert analysis.analyze(db, event, master, provider=no_dispatch) is None


def test_historical_cloud_grant_binds_original_batch_and_rejects_ambiguous_origin(db, monkeypatch):
    from backend.app import persistence
    from backend.app.groq_access import cloud_allowed
    from backend.app.imports import load_history

    history_dir = os.environ.get("HISTORY_CSV_DIR")
    if not history_dir:
        pytest.skip("HISTORY_CSV_DIR must identify the participant history fixture")
    history = load_history(Path(history_dir))
    maintainer = persistence.lookup_actor(db, "local-test-maintainer")
    master = persistence.lookup_actor(db, "local-test-master")
    batch, _ = persistence.store_history_import(db, history, maintainer["id"])
    shift = batch["shifts"][0]
    event = persistence.read_stops(db, shift["shift_id"], maintainer)[0]["event_id"]
    with db.connect() as conn:
        monkeypatch.setenv(ENV, json.dumps([grant(shift["bundle_sha256"])]))
        assert not cloud_allowed(conn, event, master, "groq", MODEL, "stop-classification", now=NOW)
        monkeypatch.setenv(ENV, json.dumps([grant(batch["bundle_sha256"])]))
        assert cloud_allowed(conn, event, master, "groq", MODEL, "stop-classification", now=NOW)
    assert persistence.read_stop(db, event, master) is None, "cloud scope does not expose the private shift"
    second = uuid4()
    with db.begin() as conn:
        conn.execute(text("INSERT INTO history_import_batches(id,actor_id,bundle_sha256) VALUES (:id,:actor,:digest)"),
                     {"id": second, "actor": maintainer["id"], "digest": "1" * 64})
        conn.execute(text("INSERT INTO history_import_files SELECT :id,filename,sha256,content "
                          "FROM history_import_files WHERE batch_id=:batch"), {"id": second, "batch": batch["batch_id"]})
        conn.execute(text("INSERT INTO history_import_shifts VALUES (:id,:shift)"), {"id": second, "shift": shift["shift_id"]})
    with db.connect() as conn:
        assert not cloud_allowed(conn, event, master, "groq", MODEL, "stop-classification", now=NOW)


@pytest.mark.parametrize("module, old, new", [
    ("evidence.py", "bisect_right(starts", "bisect_left(starts"),
    ("stop_evidence.py", "r.shift_id=e.shift_id", "r.shift_id <> e.shift_id"),
    ("stop_evidence.py", "r.record_id ASC", "r.record_id DESC"),
    ("stop_evidence.py", '"text": item["body"]', '"text": item["record_id"]'),
    ("loader.py", 'if record_id in ids:', 'if False and record_id in ids:'),
    ("loader.py", 'from .evidence import match_stops', 'from .alternate import match_stops'),
    ("persistence.py", 'from backend.app.stop_evidence import', 'from backend.app.alternate import'),
])
def test_evidence_fingerprint_detects_matching_sql_order_deduplication_and_projection(monkeypatch, module, old, new):
    from backend.app.groq_access import selection_fingerprint

    accepted = selection_fingerprint()
    read_text = Path.read_text
    changes = []

    def modified(path, *args, **kwargs):
        original = read_text(path, *args, **kwargs)
        if path.name == module:
            assert old in original
            changes.append(path)
            return original.replace(old, new, 1)
        return original

    monkeypatch.setattr(Path, "read_text", modified)
    assert accepted != selection_fingerprint()
    assert changes
