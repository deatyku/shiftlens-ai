from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from test_http_import import db as fresh_db
from test_phase42_migrations import migration_database, upgrade


@dataclass(frozen=True)
class TestBudget:
    __test__ = False
    window: str
    until: datetime
    requests: int = 1000
    tokens: int = 200_000
    tpm: int = 8000
    rpm: int | None = 30


def budget(window="test-window"):
    return TestBudget(window, datetime.now(timezone.utc) + timedelta(hours=1))


def confirm(connection, *, window="test-window", rpm=30):
    from backend.app import groq_quota as quota

    return quota.reconcile(connection, operator="fixture-operator", window=window, confirmed_rpm=rpm,
                           remaining_requests=1000, remaining_tokens=200_000, reference="fixture-receipt")


@pytest.fixture
def db(fresh_db):
    with fresh_db.begin() as conn:
        confirm(conn)
    return fresh_db


def test_rpm_requires_confirmation_in_shared_ledger(fresh_db):
    from backend.app import groq_quota as quota

    with fresh_db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget(), 100)


@pytest.mark.parametrize("invalid", [None, "2", 0, -1, True])
def test_rpm_rejects_invalid_runtime_confirmation(db, invalid):
    from backend.app import groq_quota as quota

    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), replace(budget(), rpm=invalid), 100)
    with db.begin() as conn:
        key = uuid4()
        quota.reserve(conn, key, budget(), 100)
        with pytest.raises(quota.AnalysisQuotaExceeded):
            quota.dispatch(conn, key, replace(budget(), rpm=invalid))


def test_rpm_persists_across_connections_and_window_change(db):
    from sqlalchemy import create_engine
    from backend.app import groq_quota as quota

    with db.begin() as conn:
        confirm(conn, rpm=1)
        attempt = uuid4()
        quota.reserve(conn, attempt, replace(budget(), rpm=100), 100)
        quota.dispatch(conn, attempt, budget())
        quota.finish(conn, attempt)
    reopened = create_engine(db.url)
    try:
        with reopened.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
            quota.reserve(conn, uuid4(), budget(), 100)
        with reopened.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
            quota.reserve(conn, uuid4(), budget("confirmed-next"), 100)
        with reopened.begin() as conn:
            confirm(conn, window="confirmed-next", rpm=1)
        with reopened.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
            quota.reserve(conn, uuid4(), budget("confirmed-next"), 100)
        with reopened.begin() as conn:
            conn.execute(text("UPDATE groq_quota_attempts SET created_at=created_at-interval '61 seconds', "
                              "dispatched_at=dispatched_at-interval '61 seconds' WHERE id=:id"), {"id": attempt})
            quota.reserve(conn, uuid4(), budget("confirmed-next"), 100)
    finally:
        reopened.dispose()


def test_rpm_limits_two_concurrent_senders_after_success(db):
    from backend.app import groq_quota as quota

    with db.begin() as conn:
        confirm(conn, rpm=1)

    def send(request_id):
        try:
            with db.begin() as conn:
                quota.reserve(conn, request_id, budget(), 100)
                quota.dispatch(conn, request_id, budget())
                quota.finish(conn, request_id)
        except quota.AnalysisQuotaExceeded:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(send, (uuid4(), uuid4()))) == [False, True]


def test_rpm_ceiling_and_reconcile_validation(db):
    from backend.app import groq_quota as quota

    with db.begin() as conn:
        for invalid in (0, -1, True, "30"):
            with pytest.raises(ValueError):
                confirm(conn, rpm=invalid)
        confirm(conn, rpm=100)
        assert conn.scalar(text("SELECT confirmed_rpm FROM groq_quota_reconciliations ORDER BY id DESC LIMIT 1")) == 30
        for _ in range(30):
            key = uuid4()
            quota.reserve(conn, key, replace(budget(), rpm=100), 1)
            quota.dispatch(conn, key, replace(budget(), rpm=100))
            quota.finish(conn, key)
        with pytest.raises(quota.AnalysisQuotaExceeded):
            quota.reserve(conn, uuid4(), replace(budget(), rpm=100), 1)


@pytest.mark.parametrize(("unknown", "reason"), [(True, "PROVIDER_TIMEOUT"), (True, "PROVIDER_TRANSPORT_ERROR"),
                                                (False, "PROVIDER_RATE_LIMIT")])
def test_global_block_keeps_reservation_and_ignores_window_rename(db, unknown, reason):
    from backend.app import groq_quota as quota

    attempt = uuid4()
    with db.begin() as conn:
        quota.reserve(conn, attempt, budget(), 4000)
        assert quota.inspect(conn, attempt)["state"] == "RESERVED"
    with db.begin() as conn:
        quota.dispatch(conn, attempt, budget())
        assert quota.inspect(conn, attempt)["state"] == "DISPATCHING"
    with db.begin() as conn:
        quota.finish(conn, attempt, unknown=unknown, blocked=True, reason=reason)
        row = quota.inspect(conn, attempt)
        assert row["state"] == ("UNKNOWN" if unknown else "COMPLETED")
        assert row["reserved_tokens"] == 4000 and row["reason"] == reason
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget("another-window"), 1)

    with db.begin() as conn:
        quota.reconcile(conn, operator="review-operator", window="verified-window", confirmed_rpm=30, remaining_requests=1,
                        remaining_tokens=3500, reference="groq-dashboard-ticket-1")
        row = quota.inspect(conn, attempt)
        assert row["reconciled_at"] is not None and row["reserved_tokens"] == 4000
        assert row["state"] == ("UNKNOWN" if unknown else "COMPLETED")
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget("unverified-renamed"), 1)
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget("verified-window"), 3501)
    with db.begin() as conn, pytest.raises(quota.AnalysisBusy):
        quota.reserve(conn, attempt, budget("verified-window"), 1)
    with db.begin() as conn:
        new = uuid4()
        quota.reserve(conn, new, budget("verified-window"), 3000)
        quota.dispatch(conn, new, budget("verified-window"))
        quota.finish(conn, new)
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget("verified-window"), 1)


def test_restart_recovers_lost_result_without_repeating_attempt(db):
    from backend.app import groq_quota as quota

    attempt = uuid4()
    with db.begin() as conn:
        quota.reserve(conn, attempt, budget(), 7650)
    with db.begin() as conn:
        quota.dispatch(conn, attempt, budget())
    with db.begin() as conn:
        conn.execute(text("UPDATE groq_quota_attempts SET dispatched_at=dispatched_at-interval '1 minute' "
                          "WHERE id=:id"), {"id": attempt})
    assert quota.recover(db) == 1
    assert quota.recover(db) == 0
    with db.begin() as conn:
        row = quota.inspect(conn, attempt)
        assert (row["state"], row["reason"], row["reserved_tokens"]) == ("UNKNOWN", "ANALYSIS_INTERRUPTED", 7650)
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget("restart-new-window"), 1)
    with db.begin() as conn, pytest.raises(quota.AnalysisBusy):
        quota.dispatch(conn, attempt, budget())


def test_first_window_cannot_be_renamed_even_after_success(db):
    from backend.app import groq_quota as quota

    attempt = uuid4()
    with db.begin() as conn:
        quota.reserve(conn, attempt, budget(), 1000)
        quota.dispatch(conn, attempt, budget())
        quota.finish(conn, attempt)
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget("unverified-renamed"), 1000)
    with db.begin() as conn:
        quota.reserve(conn, uuid4(), budget(), 1000)


def test_expiry_stops_reservation_and_dispatch_without_losing_reserve(db):
    from backend.app import groq_quota as quota

    expired = TestBudget("test-window", datetime.now(timezone.utc) - timedelta(seconds=1))
    attempt = uuid4()
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, attempt, expired, 1000)
    with db.begin() as conn:
        quota.reserve(conn, attempt, budget(), 1000)
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.dispatch(conn, attempt, expired)
    with db.begin() as conn:
        assert quota.inspect(conn, attempt)["state"] == "RESERVED"
        quota.finish(conn, attempt, reason="NOT_SENT")
        row = quota.inspect(conn, attempt)
        assert (row["state"], row["reserved_tokens"], row["dispatched_at"]) == ("COMPLETED", 1000, None)


def test_confirmed_lower_tpm_caps_both_request_and_rolling_minute(db):
    from backend.app import groq_quota as quota

    lower = replace(budget(), tpm=2500)
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), lower, 2501)
    with db.begin() as conn:
        attempt = uuid4()
        quota.reserve(conn, attempt, lower, 2000)
        quota.dispatch(conn, attempt, lower)
        quota.finish(conn, attempt)
    with db.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), lower, 501)
    with db.begin() as conn:
        quota.reserve(conn, uuid4(), lower, 500)


def test_reconcile_cli_rejects_non_postgresql_without_connecting(monkeypatch, capsys):
    from backend.app import groq_quota as quota, persistence

    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    monkeypatch.setattr(sys, "argv", ["groq_quota", "--database", "audit", "--operator", "owner", "--window", "w",
                                      "--confirmed-rpm", "30", "--remaining-requests", "1", "--remaining-tokens", "1000",
                                      "--reference", "r"])

    def forbidden():
        pytest.fail("Non-PostgreSQL CLI called engine_from_env")

    monkeypatch.setattr(persistence, "engine_from_env", forbidden)
    with pytest.raises(SystemExit) as error:
        quota.main()
    assert error.value.code == 2
    assert "Use an explicit PostgreSQL URL" in capsys.readouterr().err


def test_concurrent_attempts_have_one_winner_and_undispatched_recovery(db):
    from backend.app import groq_quota as quota

    def reserve(request_id):
        try:
            with db.begin() as conn:
                quota.reserve(conn, request_id, budget(), 3000)
        except quota.AnalysisBusy:
            return False
        return True

    pair = (uuid4(), uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        won = list(pool.map(reserve, pair))
    assert won.count(True) == 1
    winner = pair[won.index(True)]
    with db.begin() as conn:
        conn.execute(text("UPDATE groq_quota_attempts SET created_at=created_at-interval '1 minute' WHERE id=:id"),
                     {"id": winner})
    assert quota.recover(db) == 1
    with db.begin() as conn:
        record = quota.inspect(conn, winner)
        assert (record["state"], record["reason"], record["dispatched_at"]) == ("COMPLETED", "NOT_SENT", None)
        unsent = uuid4()
        quota.reserve(conn, unsent, budget(), 1000)
        quota.finish(conn, unsent, reason="NOT_SENT")
        assert quota.inspect(conn, unsent)["reserved_tokens"] == 1000
    with db.begin() as conn, pytest.raises(quota.AnalysisBusy):
        quota.dispatch(conn, unsent, budget())


def test_0004_upgrade_preserves_history_decisions_and_imports_old_unknown_attempt(migration_database):
    from backend.app import groq_quota as quota, persistence
    from backend.app.imports import load_history, load_shift

    engine = migration_database
    upgrade(engine, "0003_history_batches")
    maintainer = uuid4()
    actor = {"id": maintainer, "roles": ["MAINTAINER", "MASTER"]}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO actors (id,label,roles) VALUES (:id,'test-owner',:roles)"), actor)
    history, _ = persistence.store_history_import(engine, load_history(Path(os.environ["HISTORY_CSV_DIR"])), maintainer)
    seed, _ = persistence.store_import(engine, load_shift(Path(os.environ["S01_CSV_DIR"])), maintainer)
    event = UUID(persistence.read_stops(engine, UUID(seed["shift_id"]), actor)[0]["event_id"])
    persistence.write_decision(engine, event, actor, "OTHER", None, 0)
    persistence.write_decision(engine, event, actor, "CHANGEOVER", None, 1)
    legacy = uuid4()
    old_outcomes = {"PROVIDER_TIMEOUT": uuid4(), "PROVIDER_RATE_LIMIT": uuid4()}
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO analysis_requests (id, actor_id, event_id, idempotency_key, quota_window, reserved_tokens)
            VALUES (:id,:actor,:event,:id,'legacy-window',7000)
        """), {"id": legacy, "actor": maintainer, "event": event})
        for reason, attempt_id in old_outcomes.items():
            outcome_id = uuid4()
            conn.execute(text("""
                INSERT INTO ai_analyses (id,event_id,actor_id,requested_provider,actual_provider,
                    analyzed_at,prompt_version,result_origin,status,error_code)
                VALUES (:outcome,:event,:actor,'groq','groq',clock_timestamp(),'groq-v2','SYSTEM',
                    'PROVIDER_UNAVAILABLE',:reason)
            """), {"outcome": outcome_id, "reason": reason, "event": event, "actor": maintainer})
            conn.execute(text("""
                INSERT INTO analysis_requests (id,actor_id,event_id,idempotency_key,analysis_id,
                    quota_window,reserved_tokens,quota_blocked)
                VALUES (:id,:actor,:event,:id,:outcome,'legacy-window',7000,:blocked)
            """), {"id": attempt_id, "outcome": outcome_id, "actor": maintainer, "event": event,
                    "blocked": reason == "PROVIDER_RATE_LIMIT"})
        history_rows = conn.execute(text("SELECT filename,sha256,content FROM history_import_files ORDER BY filename")).all()
    upgrade(engine, "head")
    assert persistence.schema_ready(engine)
    assert persistence.read_stop(engine, event, actor)["decision_version"] == 2
    with engine.begin() as conn:
        assert conn.scalar(text("SELECT count(*) FROM stop_decisions WHERE event_id=:id"), {"id": event}) == 2
        assert conn.execute(text("SELECT filename,sha256,content FROM history_import_files ORDER BY filename")).all() == history_rows
        assert conn.scalar(text("SELECT count(*) FROM history_import_shifts WHERE batch_id=:id"),
                           {"id": history["batch_id"]}) == 9
        migrated = quota.inspect(conn, legacy)
        assert (migrated["state"], migrated["reserved_tokens"], migrated["reconciled_at"]) == ("UNKNOWN", 7000, None)
        for reason, state in (("PROVIDER_TIMEOUT", "UNKNOWN"), ("PROVIDER_RATE_LIMIT", "COMPLETED")):
            row = quota.inspect(conn, old_outcomes[reason])
            assert (row["state"], row["reason"], row["blocked"], row["reserved_tokens"]) == (state, reason, True, 7000)
    with engine.begin() as conn, pytest.raises(quota.AnalysisQuotaExceeded):
        quota.reserve(conn, uuid4(), budget("renamed"), 1)
