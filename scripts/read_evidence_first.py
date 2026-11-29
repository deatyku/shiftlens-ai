"""Read-only snapshot of the prepared demo, original journal and live receipts."""

import json
import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from backend.app import analysis, groq_demo, persistence
from scripts.prepare_evidence_first import check_previous_runs


prepared = json.loads(Path(os.environ["DEMO_PREPARED_FILE"]).read_bytes())
engine = persistence.engine_from_env()
assert (engine.url.host, engine.url.port, engine.url.database) == ("127.0.0.1", 15436, "shiftlens_eval")
assert persistence.schema_ready(engine) and analysis.APPROVED_REPORT_SHA256 is None
assert groq_demo.fingerprint(analysis.admission_id("0" * 64)) == prepared["contract_sha256"]
actor = {"id": None, "roles": ["MASTER"]}
events = {}
metrics = {}
for name, shift_id in prepared["shifts"].items():
    dashboard = persistence.read_shift(engine, shift_id, actor)
    assert dashboard is not None
    metrics[name] = {field: dashboard[field] for field in ("metrics", "time", "production", "losses")}
    for item in persistence.read_stops(engine, shift_id, actor):
        event_id = item["event_id"]
        detail = persistence.read_stop(engine, event_id, actor)
        events[item["state_record_id"]] = {field: detail[field] for field in
            ("event_id", "duration_seconds", "current_decision", "decision_version", "evidence")}
        payload, opaque = analysis.evidence_payload(UUID(event_id), detail["evidence"])
        events[item["state_record_id"]].update(provider_event_alias=payload["event_id"], provider_source_ids=opaque)
assert set(events) == set(groq_demo.EVENTS)
with engine.connect() as conn:
    conn.exec_driver_sql("SET TRANSACTION READ ONLY")
    assert conn.scalar(text("SELECT current_schema()")) == prepared["schema"]
    check_previous_runs(conn)
    shared = dict(conn.execute(text("""
        SELECT count(*) AS rolling_requests, coalesce(sum(reserved_tokens),0) AS rolling_reserve,
               (SELECT count(*) FROM public.groq_quota_attempts
                WHERE state IN ('RESERVED','DISPATCHING') OR (blocked AND reconciled_at IS NULL)) AS blocking,
               (SELECT count(*) FROM public.groq_quota_attempts) AS total_requests,
               max(greatest(created_at,dispatched_at)) AS last_activity
        FROM public.groq_quota_attempts WHERE greatest(created_at,dispatched_at)>now()-interval '24 hours'
    """)).mappings().one())
    rows = conn.execute(text("""
        SELECT q.id AS attempt_id,q.state,q.reserved_tokens,q.dispatched_at,q.finished_at,q.reason,
               q.blocked,s.record_id, r.analysis_id
        FROM public.groq_quota_attempts q
        LEFT JOIN analysis_requests r ON r.id=q.id
        LEFT JOIN stop_events e ON e.id=r.event_id
        LEFT JOIN state_intervals s ON s.id=e.state_interval_id
        WHERE q.quota_window=:window ORDER BY q.dispatched_at NULLS LAST,q.created_at
    """), {"window": groq_demo.ACCEPTANCE_WINDOW}).mappings()
    attempts = []
    for row in rows:
        entry = dict(row)
        if row["analysis_id"] is not None:
            entry["receipt"] = analysis._saved(conn, row["analysis_id"])
        attempts.append(entry)
print(json.dumps({"events": events, "metrics": metrics, "attempts": attempts, "shared": shared}, ensure_ascii=True,
                 default=str, sort_keys=True))
