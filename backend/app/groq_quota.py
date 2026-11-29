"""Durable free-tier quota for one Groq account and its shared PostgreSQL ledger."""

import argparse
from datetime import datetime, timezone
import os
import re

from sqlalchemy import text
from sqlalchemy.exc import ArgumentError


QUOTA_LOCK = 731849112
FREE_RPM, FREE_TPM, FREE_RPD, FREE_TPD = 30, 8000, 1000, 200_000


class AnalysisBusy(Exception):
    pass


class AnalysisQuotaExceeded(Exception):
    pass


def _row(connection, sql, **parameters):
    return connection.execute(text(sql), parameters).mappings().first()


def lock(connection):
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": QUOTA_LOCK})


def inspect(connection, request_id):
    return _row(connection, "SELECT * FROM groq_quota_attempts WHERE id=:id", id=request_id)


def _latest_reconciliation(connection):
    return _row(connection, "SELECT * FROM groq_quota_reconciliations ORDER BY id DESC LIMIT 1")


def parse_confirmed_rpm(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) == 0:
        raise ValueError("A positive confirmed RPM is required")
    return min(FREE_RPM, int(value))


def _confirmed_window(connection, budget):
    if getattr(budget, "demo", False):
        # The separate demo permit authorizes a bounded local reserve, not a provider TPD balance.
        return None, 1
    latest = _latest_reconciliation(connection)
    configured = getattr(budget, "rpm", None)
    if latest is None or latest["quota_window"] != budget.window or type(configured) is not int or configured <= 0:
        raise AnalysisQuotaExceeded
    return latest, min(FREE_RPM, configured, latest["confirmed_rpm"])


def reserve(connection, request_id, budget, tokens):
    lock(connection)
    if inspect(connection, request_id) is not None:
        raise AnalysisBusy
    tpm = min(FREE_TPM, getattr(budget, "tpm", FREE_TPM))
    if budget.until <= datetime.now(timezone.utc) or not 1 <= tokens <= tpm:
        raise AnalysisQuotaExceeded
    latest, rpm = _confirmed_window(connection, budget)
    cutoff = latest["verified_at"] if latest is not None else None
    counts = _row(connection, """
        SELECT count(*) FILTER (WHERE occurred_at > statement_timestamp()-make_interval(secs=>:spacing)) AS rpm,
            coalesce(sum(reserved_tokens) FILTER (WHERE occurred_at > now()-interval '1 minute'),0) AS tpm,
            count(*) FILTER (WHERE quota_window=:window) AS rpd,
            coalesce(sum(reserved_tokens) FILTER (WHERE quota_window=:window),0) AS tpd,
            count(*) FILTER (WHERE occurred_at > now()-interval '24 hours') AS rolling_rpd,
            coalesce(sum(reserved_tokens) FILTER (WHERE occurred_at > now()-interval '24 hours'),0) AS rolling_tpd,
            count(*) FILTER (WHERE created_at >= :cutoff) AS since_verified_requests,
            coalesce(sum(reserved_tokens) FILTER (WHERE created_at >= :cutoff),0) AS since_verified_tokens,
            bool_or(state IN ('RESERVED','DISPATCHING')) AS pending,
            bool_or(blocked AND reconciled_at IS NULL) AS unreconciled
        FROM (SELECT *,greatest(created_at,dispatched_at) AS occurred_at FROM groq_quota_attempts) attempts
    """, window=budget.window, cutoff=cutoff, spacing=61 if getattr(budget, "demo", False) else 60)
    if counts["unreconciled"]:
        raise AnalysisQuotaExceeded
    if counts["pending"]:
        raise AnalysisBusy
    if (counts["rpm"] >= rpm or counts["tpm"] + tokens > tpm
            or counts["rolling_rpd"] >= FREE_RPD or counts["rolling_tpd"] + tokens > FREE_TPD
            or counts["rpd"] >= budget.requests or counts["tpd"] + tokens > budget.tokens):
        raise AnalysisQuotaExceeded
    if latest is not None and (counts["since_verified_requests"] >= latest["remaining_requests"]
                               or counts["since_verified_tokens"] + tokens > latest["remaining_tokens"]):
        raise AnalysisQuotaExceeded
    connection.execute(text("""
        INSERT INTO groq_quota_attempts (id,quota_window,reserved_tokens,state)
        VALUES (:id,:window,:tokens,'RESERVED')
    """), {"id": request_id, "window": budget.window, "tokens": tokens})


def dispatch(connection, request_id, budget):
    lock(connection)
    if budget.until <= datetime.now(timezone.utc):
        raise AnalysisQuotaExceeded
    _, rpm = _confirmed_window(connection, budget)
    recent = _row(connection, """
        SELECT count(*) AS total FROM groq_quota_attempts
        WHERE id<>:id AND greatest(created_at,dispatched_at) > statement_timestamp()-make_interval(secs=>:spacing)
    """, id=request_id, spacing=61 if getattr(budget, "demo", False) else 60)
    if recent["total"] >= rpm:
        raise AnalysisQuotaExceeded
    transition = _row(connection, """
        UPDATE groq_quota_attempts SET state='DISPATCHING',dispatched_at=clock_timestamp()
        WHERE id=:id AND state='RESERVED' AND quota_window=:window
            AND created_at > clock_timestamp()-interval '20 seconds'
            AND NOT EXISTS (SELECT 1 FROM groq_quota_attempts WHERE blocked AND reconciled_at IS NULL)
        RETURNING id
    """, id=request_id, window=budget.window)
    if transition is None:
        raise AnalysisBusy


def finish(connection, request_id, *, unknown=False, blocked=False, reason=None):
    lock(connection)
    transition = _row(connection, """
        UPDATE groq_quota_attempts
        SET state=:state, finished_at=clock_timestamp(), blocked=:blocked, reason=:reason
        WHERE id=:id AND (state='DISPATCHING' OR (state='RESERVED' AND NOT :blocked))
        RETURNING id
    """, id=request_id, state="UNKNOWN" if unknown else "COMPLETED", blocked=unknown or blocked, reason=reason)
    if transition is None:
        raise AnalysisBusy


def recover(engine):
    """Persist stale work before callers enter a quota transaction that may roll back."""
    with engine.begin() as connection:
        lock(connection)
        result = connection.execute(text("""
            UPDATE groq_quota_attempts
            SET state=CASE WHEN state='DISPATCHING' THEN 'UNKNOWN' ELSE 'COMPLETED' END,
                finished_at=clock_timestamp(), blocked=(state='DISPATCHING'),
                reason=CASE WHEN state='DISPATCHING' THEN 'ANALYSIS_INTERRUPTED' ELSE 'NOT_SENT' END
            WHERE state IN ('RESERVED','DISPATCHING')
                AND coalesce(dispatched_at,created_at) <= clock_timestamp()-interval '20 seconds'
        """))
        return result.rowcount


def reconcile(connection, *, operator, window, confirmed_rpm, remaining_requests, remaining_tokens, reference):
    """Record a separately verified provider allowance and release the shared block."""
    if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", value)
               for value in (operator, window, reference)):
        raise ValueError("Use short non-secret identifiers for operator, window and reference")
    if (type(confirmed_rpm) is not int or confirmed_rpm <= 0
            or type(remaining_requests) is not int or not 0 <= remaining_requests <= FREE_RPD
            or type(remaining_tokens) is not int or not 0 <= remaining_tokens <= FREE_TPD):
        raise ValueError("Confirmed allowance is outside free-tier limits")
    lock(connection)
    if _row(connection, "SELECT id FROM groq_quota_attempts WHERE state IN ('RESERVED','DISPATCHING') LIMIT 1"):
        raise AnalysisBusy
    confirmed = _row(connection, """
        INSERT INTO groq_quota_reconciliations (operator,quota_window,confirmed_rpm,remaining_requests,remaining_tokens,reference)
        VALUES (:operator,:window,:rpm,:requests,:tokens,:reference) RETURNING id,verified_at
    """, operator=operator, window=window, rpm=min(FREE_RPM, confirmed_rpm), requests=remaining_requests,
                         tokens=remaining_tokens, reference=reference)
    connection.execute(text("""
        UPDATE groq_quota_attempts SET reconciled_at=:verified_at WHERE blocked AND reconciled_at IS NULL
    """), {"verified_at": confirmed["verified_at"]})
    return confirmed["id"]


def main():
    from backend.app import persistence

    parser = argparse.ArgumentParser(description="Record a separately confirmed local Groq free allowance.")
    parser.add_argument("--database", required=True)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--window", required=True)
    parser.add_argument("--confirmed-rpm", required=True, type=parse_confirmed_rpm)
    parser.add_argument("--remaining-requests", required=True, type=int)
    parser.add_argument("--remaining-tokens", required=True, type=int)
    parser.add_argument("--reference", required=True, help="Non-secret operator reference for the provider quota check")
    args = parser.parse_args()
    if not os.environ.get("DATABASE_URL"):
        parser.error("Set DATABASE_URL for the shared local quota database")
    try:
        url = persistence.postgres_url()
    except (ArgumentError, ValueError):
        parser.error("Use an explicit PostgreSQL URL")
    if url.database != args.database or url.host not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("DATABASE_URL must match the explicitly named local database")
    engine = persistence.engine_from_env()
    if not persistence.schema_ready(engine):
        parser.error("Apply the database migrations first")
    recover(engine)
    with engine.begin() as connection:
        number = reconcile(connection, operator=args.operator, window=args.window, reference=args.reference,
                           confirmed_rpm=args.confirmed_rpm,
                           remaining_requests=args.remaining_requests, remaining_tokens=args.remaining_tokens)
    print(f"Groq quota reconciliation recorded: {number}")


if __name__ == "__main__":
    main()
