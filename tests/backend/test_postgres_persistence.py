from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from backend.app.imports import load_shift


def test_persistence_contract_available():
    from backend.app.persistence import schema_ready

    assert not schema_ready(None)


@pytest.fixture
def database():
    url = os.environ.get("POSTGRES_TEST_URL")
    if not url:
        pytest.skip("POSTGRES_TEST_URL must refer to local PostgreSQL")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("Integration tests require local PostgreSQL")
    admin = create_engine(parsed)
    schema = f"shiftlens_test_{uuid4().hex}"
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(parsed, connect_args={"options": f"-csearch_path={schema}"})
    try:
        config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.fixture
def participant_bundle():
    directory = os.environ.get("S01_CSV_DIR")
    if not directory:
        pytest.skip("S01_CSV_DIR must refer to the participant S01 CSVs")
    return load_shift(Path(directory))


def maintainer(database):
    actor_id = uuid4()
    with database.begin() as conn:
        conn.execute(text("INSERT INTO actors VALUES (:id, 'test', ARRAY['MAINTAINER','MASTER'], true)"),
                     {"id": actor_id})
    return actor_id


def test_concurrent_repeat_persists_one_bundle(database, participant_bundle, monkeypatch):
    from backend.app.persistence import list_shifts, read_shift, schema_ready, store_import

    assert schema_ready(database)
    actor = maintainer(database)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: store_import(database, participant_bundle, actor), range(2))
    assert sorted([first[1], second[1]]) == [False, True]
    assert first[0]["shift_id"] == second[0]["shift_id"]
    assert first[0]["import_id"] == second[0]["import_id"]
    with database.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM imports")) == 1
        assert conn.scalar(text("SELECT count(*) FROM source_files")) == 7
        originals = dict(conn.execute(text("SELECT filename,content FROM source_files")).all())
    assert originals == {name: source.content for name, source in participant_bundle.source_files.items()}
    assert list_shifts(database) == []
    monkeypatch.setenv("PUBLIC_BUNDLE_SHA256", participant_bundle.bundle_sha256)
    assert len(list_shifts(database)) == 1
    result = read_shift(database, UUID(first[0]["shift_id"]))
    assert result["metrics"]["oee_percent"] == "76.00"
    assert result["production"]["good"] == 1368


def test_actor_auth_checks_hash_expiry_and_revocation(database):
    from backend.app.persistence import lookup_actor

    actor = maintainer(database)
    token = "local-test-token"
    now = datetime.now(timezone.utc)
    with database.begin() as conn:
        conn.execute(text("""INSERT INTO access_tokens
            (id,actor_id,token_sha256,issued_at,expires_at)
            VALUES (:id,:actor,:digest,:issued,:expires)"""),
            {"id": uuid4(), "actor": actor, "digest": sha256(token.encode()).hexdigest(),
             "issued": now - timedelta(minutes=1), "expires": now + timedelta(minutes=1)})
    assert lookup_actor(database, token) == {"id": actor, "roles": ["MAINTAINER", "MASTER"]}
    assert lookup_actor(database, "incorrect") is None
    with database.begin() as conn:
        conn.execute(text("UPDATE access_tokens SET revoked_at=now()"))
    assert lookup_actor(database, token) is None


def test_import_rolls_back_bytes_and_rows_after_database_rejection(database, participant_bundle):
    from backend.app.persistence import store_import

    actor = maintainer(database)
    with database.begin() as conn:
        conn.execute(text("ALTER TABLE quality_summaries ADD CONSTRAINT force_rollback CHECK (produced < 0)"))
    with pytest.raises(IntegrityError):
        store_import(database, participant_bundle, actor)
    with database.connect() as conn:
        for name in ("machines", "imports", "source_files", "shifts", "state_intervals", "cycles", "quality_summaries"):
            assert conn.scalar(text(f"SELECT count(*) FROM {name}")) == 0


def test_concurrent_decisions_have_one_winner_and_one_conflict(database, participant_bundle):
    from backend.app.persistence import DecisionConflict, read_shift, read_stops, store_import, write_decision

    actor_id = maintainer(database)
    actor = {"id": actor_id, "roles": ["MASTER", "MAINTAINER"]}
    imported, _ = store_import(database, participant_bundle, actor_id)
    shift_id = UUID(imported["shift_id"])
    stop = read_stops(database, shift_id, actor)[0]
    event_id = UUID(stop["event_id"])

    def save(category):
        try:
            return write_decision(database, event_id, actor, category, None, 0)
        except DecisionConflict as error:
            return error.current_version

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(save, ("CHANGEOVER", "OTHER")))
    assert [outcome for outcome in outcomes if isinstance(outcome, int)] == [1]
    result, = (outcome for outcome in outcomes if isinstance(outcome, dict))
    assert result["decision"]["version"] == 1
    assert result["downtime_by_reason"]["total_seconds"] == 3000
    assert read_shift(database, shift_id, actor)["metrics"]["oee_percent"] == "76.00"
