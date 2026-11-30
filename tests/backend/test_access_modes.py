from fastapi.testclient import TestClient
from sqlalchemy import text

from test_history_api import imported_history
from test_history_read_grants import grant, token
from test_http_import import auth, bundle, db


def test_access_modes_follow_token_roles_and_live_grants(db, imported_history, monkeypatch):
    from backend.app.main import app

    path = "/api/v1/access"
    digest = imported_history["S01"]["bundle_sha256"]
    monkeypatch.setenv("SHIFTLENS_HISTORY_READ_BUNDLE_SHA256", digest)
    identifier, headers = token(db)
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer unrecognized"}).status_code == 401
        master = client.get(path, headers=auth("master"))
        assert master.json() == {"master": True, "history": False}
        assert master.headers["Cache-Control"] == "private, no-store"
        assert client.get(path, headers=headers).json() == {"master": False, "history": False}
        grant(db, identifier, digest)
        assert client.get(path, headers=headers).json() == {"master": False, "history": True}
        with db.begin() as connection:
            connection.execute(text("UPDATE access_tokens SET revoked_at=now() WHERE id=:id"), {"id": identifier})
        assert client.get(path, headers=headers).status_code == 401
        with db.begin() as connection:
            connection.execute(text("""
                UPDATE access_tokens SET revoked_at=NULL, issued_at=now()-interval '2 hours',
                    expires_at=now()-interval '1 hour' WHERE id=:id
            """), {"id": identifier})
        assert client.get(path, headers=headers).status_code == 401
