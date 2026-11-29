import hashlib
import os
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, make_url, text


@pytest.fixture
def db(monkeypatch):
    address = os.environ.get("POSTGRES_TEST_URL")
    if not address:
        pytest.skip("POSTGRES_TEST_URL is required for PostgreSQL integration")
    assert make_url(address).get_backend_name() == "postgresql"
    server = create_engine(address)
    schema = f"phase3_{uuid4().hex}"
    with server.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    test_url = make_url(address).update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(test_url)
    monkeypatch.setenv("DATABASE_URL", test_url.render_as_string(hide_password=False))
    monkeypatch.delenv("PUBLIC_BUNDLE_SHA256", raising=False)
    try:
        config = Config("alembic.ini")
        command.upgrade(config, "head")
        with engine.begin() as connection:
            for role, token in (("MAINTAINER", "local-test-maintainer"), ("MASTER", "local-test-master")):
                actor = uuid4()
                connection.execute(text(
                    "INSERT INTO actors (id,label,roles,is_active) VALUES (:id,:label,ARRAY[:label],true)"
                ), {"id": actor, "label": role})
                connection.execute(text(
                    "INSERT INTO access_tokens (id,actor_id,token_sha256,issued_at,expires_at) "
                    "VALUES (:id,:actor,:digest,now(),now()+interval '1 hour')"
                ), {"id": uuid4(), "actor": actor, "digest": hashlib.sha256(token.encode()).hexdigest()})
        yield engine
    finally:
        engine.dispose()
        with server.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        server.dispose()


@pytest.fixture
def bundle():
    source = os.environ.get("S01_CSV_DIR")
    if not source:
        pytest.skip("S01_CSV_DIR is required for participant integration")
    return {p.stem: (p.name, p.read_bytes(), "text/csv") for p in Path(source).glob("*.csv")}


def auth(role="maintainer"):
    return {"Authorization": f"Bearer local-test-{role}"}


def test_phase3_contract_is_registered():
    from backend.app.main import app

    paths = app.openapi()["paths"]
    assert "post" in paths["/api/v1/imports"]
    assert "get" in paths["/api/v1/shifts/{shift_id}"]
    assert "put" in paths["/api/v1/stop-events/{event_id}/decision"]


def test_phase4_analysis_requires_master_rights():
    from backend.app.main import app

    with TestClient(app) as client:
        response = client.post(f"/api/v1/stop-events/{uuid4()}/analyses")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_REQUIRED"


def test_authorized_import_replay_conflict_readback_and_decision(db, bundle, monkeypatch):
    from backend.app.main import app

    with TestClient(app) as client:
        assert client.get("/readyz").status_code == 200
        assert client.post("/api/v1/imports", files=bundle).status_code == 401
        assert client.post("/api/v1/imports", files=bundle, headers=auth("master")).status_code == 403
        created = client.post("/api/v1/imports", files=bundle, headers=auth())
        assert created.status_code == 201, created.text
        data = created.json()
        replay = client.post("/api/v1/imports", files=bundle, headers=auth())
        assert replay.status_code == 200
        assert replay.json() == {**data, "created": False}
        changed = dict(bundle)
        name, contents, media_type = changed["shifts"]
        changed["shifts"] = name, contents.replace(b",1500", b",1501"), media_type
        assert client.post("/api/v1/imports", files=changed, headers=auth()).status_code == 409
        shift = f"/api/v1/shifts/{data['shift_id']}"
        assert client.get(shift).status_code == 404
        monkeypatch.setenv("PUBLIC_BUNDLE_SHA256", data["bundle_sha256"])
        monkeypatch.delenv("SHIFTLENS_GROQ_ADMISSION", raising=False)
        detail = client.get(shift).json()
        assert detail["metrics"]["oee_percent"] == "76.00"
        assert detail["production"]["plan_completion_percent"] == "91.20"
        assert "downtime_by_reason" not in detail
        assert len(client.get(shift + "/timeline").json()["items"]) == 7
        stop = client.get(shift + "/stop-events").json()["items"][0]
        path = f"/api/v1/stop-events/{stop['event_id']}"
        assert len(client.get(path).json()["evidence"]) == 2
        assert "current_decision" not in client.get(path).json()
        retry_key = str(uuid4())
        analysis_headers = {**auth("master"), "Idempotency-Key": retry_key}
        attempt = client.post(path + "/analyses", headers=analysis_headers)
        assert attempt.status_code == 201, attempt.text
        assert attempt.json()["status"] == "PROVIDER_UNAVAILABLE"
        assert attempt.json()["result_origin"] == "SYSTEM"
        replay_analysis = client.post(path + "/analyses", headers=analysis_headers)
        assert replay_analysis.json()["analysis_id"] == attempt.json()["analysis_id"]
        assert client.put(path + "/decision", headers=auth(), json={
            "category": "BREAKDOWN", "expected_version": 0
        }).status_code == 403
        decision = client.put(path + "/decision", headers=auth("master"), json={
            "category": "BREAKDOWN", "expected_version": 0
        })
        assert decision.status_code == 200, decision.text
        assert decision.json()["downtime_by_reason"]["breakdown_seconds"] == 1800
        assert client.put(path + "/decision", headers=auth("master"), json={
            "category": "OTHER", "expected_version": 0
        }).status_code == 409
        assert client.get(shift).json()["metrics"]["oee_percent"] == "76.00"
    with db.connect() as connection:
        for table, count in (("imports", 1), ("source_files", 7), ("cycles", 720), ("stop_decisions", 1), ("ai_analyses", 1)):
            assert connection.scalar(text(f"SELECT count(*) FROM {table}")) == count


def test_invalid_bundle_and_large_body_do_not_write(db, bundle):
    from backend.app.main import app

    with TestClient(app) as client:
        invalid = dict(bundle)
        del invalid["quality"]
        rejected = client.post("/api/v1/imports", files=invalid, headers=auth())
        assert rejected.status_code == 422
        assert rejected.json()["error"]["details"]["issues"]
        name, data, kind = bundle["quality"]
        invalid = {**bundle, "quality": (name, data.replace(b",1440,", b",1441,"), kind)}
        rejected = client.post("/api/v1/imports", files=invalid, headers=auth())
        assert rejected.status_code == 422
        assert rejected.json()["error"]["details"]["issues"][0]["code"] == "PRODUCTION_MISMATCH"
        oversized = {**bundle, "quality": (name, b"x" * (2 * 1024 * 1024), kind)}
        assert client.post("/api/v1/imports", files=oversized, headers=auth()).status_code == 413
    with db.connect() as connection:
        for table in ("imports", "source_files", "shifts", "cycles", "stop_events"):
            assert connection.scalar(text(f"SELECT count(*) FROM {table}")) == 0
