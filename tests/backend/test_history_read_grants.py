
import hashlib
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from test_history_api import HISTORY, imported_history
from test_http_import import auth, bundle, db


def token(db, role="HISTORY_READER"):
    token_id, actor_id = uuid4(), uuid4()
    value = f"synthetic-test-{token_id}"
    with db.begin() as connection:
        connection.execute(text("INSERT INTO actors(id,label,roles) VALUES(:id,'test',ARRAY[:role])"),
                           dict(id=actor_id, role=role))
        connection.execute(text("""
            INSERT INTO access_tokens(id,actor_id,token_sha256,issued_at,expires_at)
            VALUES(:id,:actor,:digest,now(),now()+interval '1 hour')
        """), dict(id=token_id, actor=actor_id, digest=hashlib.sha256(value.encode()).hexdigest()))
    return token_id, {"Authorization": f"Bearer {value}"}


def grant(db, token_id, digest, expiry="1 hour"):
    with db.begin() as connection:
        connection.execute(text("""
            INSERT INTO history_read_grants(access_token_id,bundle_sha256,expires_at)
            VALUES(:token,:digest,now()+CAST(:expiry AS interval))
        """), dict(token=token_id, digest=digest, expiry=expiry))


def historical_digest(db):
    with db.connect() as connection:
        return connection.scalar(text("SELECT bundle_sha256 FROM history_import_batches"))


def test_granted_token_only_sees_original_bundle_scope(db, imported_history, monkeypatch):
    from backend.app.main import app

    token_id, headers = token(db)
    base, advanced = imported_history["S01"], historical_digest(db)
    hidden = imported_history["S10"]["shift_id"]
    monkeypatch.setenv("SHIFTLENS_HISTORY_READ_BUNDLE_SHA256", f"{base['bundle_sha256']},{advanced}")
    with TestClient(app, headers=headers) as client:
        assert client.get(HISTORY).status_code == 403
        grant(db, token_id, base["bundle_sha256"])
        assert client.get(HISTORY).json()["pagination"]["total"] == 1
        visible = client.get(HISTORY, params={"machine_id": base["machine_id"], "offset": 1, "limit": 1}).json()
        assert visible == {"items": [], "pagination": {"limit": 1, "offset": 1, "total": 1}}
        empty = client.get(HISTORY, params={"source_shift_id": "S10", "offset": 3})
        assert empty.json() == {"items": [], "pagination": {"limit": 25, "offset": 3, "total": 0}}
        assert empty.headers["Cache-Control"] == "private, no-store"
        for suffix in ("", "/timeline", "/slow-cycles"):
            allowed = client.get(f"{HISTORY}/{base['shift_id']}{suffix}")
            assert allowed.status_code == 200
            assert allowed.headers["Cache-Control"] == "private, no-store"
            responses = [client.get(f"{HISTORY}/{value}{suffix}") for value in (hidden, uuid4())]
            assert [response.status_code for response in responses] == [404, 404]
            assert responses[0].json()["error"] == responses[1].json()["error"]
        s01 = client.get(f"{HISTORY}/{base['shift_id']}").json()
        assert s01["metrics"]["oee_percent"] == "76.00"
        grant(db, token_id, advanced)
        assert client.get(HISTORY, params={"limit": 2, "offset": 8}).json()["pagination"]["total"] == 10
        s10 = client.get(f"{HISTORY}/{hidden}").json()
        assert s10["metrics"]["scope"] == "OBSERVED_WINDOW"
        assert s10["metrics"]["full_shift_oee_percent"] is None
        assert any(row["kind"] == "NO_SIGNAL" for row in client.get(f"{HISTORY}/{hidden}/timeline").json()["items"])
        s06 = imported_history["S06"]["shift_id"]
        assert client.get(f"{HISTORY}/{s06}").json()["production"]["reject_rate_percent"] == "4.00"
        assert len(client.get(f"{HISTORY}/{s06}/slow-cycles").json()["items"]) == 4
        assert client.post("/api/v1/imports").status_code == 403
        event = next(row["event_id"] for row in client.get(f"{HISTORY}/{base['shift_id']}/timeline").json()["items"]
                     if row["event_id"])
        assert client.put(f"/api/v1/stop-events/{event}/decision",
                          json={"category": "OTHER", "expected_version": 0}).status_code == 403
        assert client.post(f"/api/v1/stop-events/{event}/analyses",
                           headers={**headers, "Idempotency-Key": str(uuid4())}).status_code == 403
        assert client.get(f"/api/v1/shifts/{hidden}").status_code == 404
        for invalid in ("", f"{advanced},broken", f"{base['bundle_sha256']},"):
            monkeypatch.setenv("SHIFTLENS_HISTORY_READ_BUNDLE_SHA256", invalid)
            assert client.get(HISTORY).status_code == 403
        assert client.get(HISTORY, headers=auth()).json()["pagination"]["total"] == 10


@pytest.mark.parametrize("kind", ["projection_hash", "orphan", "ambiguous", "missing_original"])
def test_unverified_historical_provenance_is_hidden(db, imported_history, monkeypatch, kind):
    from backend.app.main import app

    advanced = historical_digest(db)
    shift = imported_history["S10"]
    allowed = shift["bundle_sha256"] if kind == "projection_hash" else advanced
    monkeypatch.setenv("SHIFTLENS_HISTORY_READ_BUNDLE_SHA256", allowed)
    token_id, headers = token(db, "OPERATOR")
    grant(db, token_id, allowed)
    with db.begin() as connection:
        if kind == "orphan":
            connection.execute(text("DELETE FROM history_import_shifts WHERE shift_id=:id"),
                               {"id": shift["shift_id"]})
        elif kind == "ambiguous":
            second = uuid4()
            connection.execute(text("""
                INSERT INTO history_import_batches(id,actor_id,bundle_sha256)
                SELECT :id,actor_id,:digest FROM history_import_batches LIMIT 1
            """), {"id": second, "digest": "a" * 64})
            connection.execute(text("INSERT INTO history_import_shifts VALUES(:batch,:shift)"),
                               {"batch": second, "shift": shift["shift_id"]})
        elif kind == "missing_original":
            connection.execute(text("DELETE FROM history_import_files WHERE filename='notes.csv'"))
    with TestClient(app, headers=headers) as client:
        if kind == "projection_hash":
            assert client.get(HISTORY).status_code == 403
            monkeypatch.setenv("SHIFTLENS_HISTORY_READ_BUNDLE_SHA256", advanced)
            assert client.get(HISTORY).status_code == 403
            return
        result = client.get(HISTORY, params={"source_shift_id": "S10"}).json()
        assert result["pagination"]["total"] == 0
        for suffix in ("", "/timeline", "/slow-cycles"):
            assert client.get(f"{HISTORY}/{shift['shift_id']}{suffix}").status_code == 404


def test_grant_is_token_bound_and_revocation_or_expiry_applies_to_all_routes(db, imported_history, monkeypatch):
    from backend.app.main import app

    digest = historical_digest(db)
    monkeypatch.setenv("SHIFTLENS_HISTORY_READ_BUNDLE_SHA256", digest)
    token_id, headers = token(db, "MASTER")
    other_id, other = token(db, "MASTER")
    with db.begin() as connection:
        connection.execute(text("""
            UPDATE access_tokens SET actor_id=(SELECT actor_id FROM access_tokens WHERE id=:id)
            WHERE id=:other
        """), {"id": token_id, "other": other_id})
    grant(db, token_id, digest)
    paths = [HISTORY, *(f"{HISTORY}/{imported_history['S10']['shift_id']}{suffix}"
                        for suffix in ("", "/timeline", "/slow-cycles"))]
    with TestClient(app) as client:
        for path in paths:
            assert client.get(path, headers=other).status_code == 403
            assert client.get(path, headers=headers).status_code == 200
        for update, expected in (
            ("UPDATE history_read_grants SET revoked_at=now()", 403),
            ("UPDATE history_read_grants SET revoked_at=NULL, expires_at=now()-interval '1 second'", 403),
            ("UPDATE access_tokens SET expires_at=now()-interval '1 second', issued_at=now()-interval '1 hour'", 401),
            ("UPDATE access_tokens SET expires_at=now()+interval '1 hour', revoked_at=now()", 401),
        ):
            with db.begin() as connection:
                connection.execute(text(update))
            assert all(client.get(path, headers=headers).status_code == expected for path in paths)
