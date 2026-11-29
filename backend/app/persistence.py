"""PostgreSQL boundary for shift imports, dashboards and historical analytics."""
from datetime import timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import URL, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from backend.app.oee import OeeResult, display, ratio
from backend.app.stop_evidence import attach_demo_citations, read_evidence, store_evidence
from backend.app.groq_demo import FIXTURE_BUNDLE, PROMPT_VERSION as DEMO_PROMPT_VERSION


class ImportConflict(Exception):
    pass


class DecisionConflict(Exception):
    def __init__(self, current_version):
        self.current_version = current_version
        super().__init__("The stop decision version has changed")


def postgres_url():
    configured = os.environ.get("DATABASE_URL")
    if configured:
        if configured.startswith("postgres://"):
            configured = "postgresql://" + configured.removeprefix("postgres://")
        url = make_url(configured)
        if url.get_backend_name() != "postgresql":
            raise ValueError("DATABASE_URL must use PostgreSQL")
        return url.set(drivername="postgresql+psycopg")

    password = os.environ.get("POSTGRES_PASSWORD")
    if not password:
        return None
    return URL.create(
        "postgresql+psycopg", username=os.environ.get("POSTGRES_USER", "shiftlens"),
        password=password, host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        database=os.environ.get("POSTGRES_DB", "shiftlens"),
    )


@lru_cache(maxsize=1)
def _engine(url):
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3}, hide_parameters=True)


def engine_from_env():
    url = postgres_url()
    return _engine(url) if url is not None else None


@lru_cache(maxsize=1)
def _migration_heads():
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    return set(ScriptDirectory.from_config(config).get_heads())


def schema_ready(engine):
    if engine is None:
        return False
    try:
        with engine.connect() as connection:
            current = set(connection.scalars(text("SELECT version_num FROM alembic_version")))
        return current == _migration_heads()
    except SQLAlchemyError:
        return False


def _row(connection, sql, **parameters):
    return connection.execute(text(sql), parameters).mappings().first()


def _rows(connection, sql, **parameters):
    return connection.execute(text(sql), parameters).mappings().all()


def _utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _local(value, offset):
    return value.astimezone(timezone(timedelta(minutes=offset))).isoformat() if value is not None else None


def _duration(start, end):
    return (end - start) // timedelta(seconds=1)


def _role(actor, role):
    return actor is not None and role in actor["roles"]


def lookup_actor(engine, token, *, include_token=False):
    digest = sha256(token.encode("utf-8")).hexdigest()
    token_column = ", t.id AS token_id" if include_token else ""
    with engine.connect() as connection:
        result = _row(connection, f"""
            SELECT a.id, a.roles{token_column} FROM actors a JOIN access_tokens t ON t.actor_id = a.id
            WHERE t.token_sha256 = :digest AND a.is_active AND t.revoked_at IS NULL
                AND t.issued_at <= now() AND t.expires_at > now()
        """, digest=digest)
    return dict(result) if result is not None else None


def _store_normalized(connection, bundle, shift_id):
    intervals = {}
    for state in bundle.states:
        interval_id = uuid4()
        intervals[state.record_id] = interval_id
        connection.execute(text("""
            INSERT INTO state_intervals (id, shift_id, record_id, start_at, end_at, kind)
            VALUES (:id,:shift,:record,:start,:end,:kind)
        """), dict(id=interval_id, shift=shift_id, record=state.record_id,
                  start=state.start, end=state.end, kind=state.kind))

    if bundle.planned_breaks:
        connection.execute(text("""
            INSERT INTO planned_breaks (shift_id,start_at,end_at) VALUES (:shift,:start,:end)
        """), [dict(shift=shift_id, start=item.start, end=item.end) for item in bundle.planned_breaks])
    if bundle.cycles:
        connection.execute(text("""
            INSERT INTO cycles (shift_id,cycle_no,end_at,duration_s,produced)
            VALUES (:shift,:number,:end,:seconds,:produced)
        """), [dict(shift=shift_id, number=item.cycle_no, end=item.end,
                   seconds=item.duration_s, produced=item.produced) for item in bundle.cycles])
    quality = bundle.quality
    connection.execute(text("""
        INSERT INTO quality_summaries (shift_id,scope,produced,rejected)
        VALUES (:shift,:scope,:produced,:rejected)
    """), dict(shift=shift_id, scope=quality.scope, produced=quality.produced, rejected=quality.rejected))

    store_evidence(connection, bundle, shift_id, intervals)


def _lock_machines(connection, machines):
    for machine in sorted(set(machines)):
        connection.execute(text("INSERT INTO machines (id) VALUES (:machine) ON CONFLICT DO NOTHING"),
                           {"machine": machine})
        connection.execute(text("SELECT id FROM machines WHERE id=:machine FOR UPDATE"), {"machine": machine})


def _store_import(connection, bundle, actor_id):
    shift = bundle.shift
    existing = _row(connection, """
        SELECT i.id AS import_id, s.id AS shift_id, i.bundle_sha256, i.imported_at
        FROM shifts s JOIN imports i ON i.id = s.import_id
        WHERE s.machine_id = :machine AND s.source_shift_id = :source_shift
    """, machine=shift.machine_id, source_shift=shift.shift_id)
    if existing and existing["bundle_sha256"] != bundle.bundle_sha256:
        raise ImportConflict

    created = existing is None
    if created:
        import_id, shift_id = uuid4(), uuid4()
        offset = shift.start.utcoffset() // timedelta(minutes=1)
        added = _row(connection, """
            INSERT INTO imports (id,actor_id,bundle_sha256) VALUES (:id,:actor,:digest)
            RETURNING imported_at
        """, id=import_id, actor=actor_id, digest=bundle.bundle_sha256)
        imported_at = added["imported_at"]
        connection.execute(text("""
            INSERT INTO source_files (import_id,filename,sha256,content)
            VALUES (:id,:name,:digest,:content)
        """), [dict(id=import_id, name=name, digest=source.sha256, content=source.content)
               for name, source in bundle.source_files.items()])
        connection.execute(text("""
            INSERT INTO shifts (id,import_id,machine_id,source_shift_id,product,start_at,end_at,
                source_utc_offset_minutes,planned_seconds,ideal_cycle_s,active_cavities,target_good)
            VALUES (:id,:import_id,:machine,:source_shift,:product,:start,:end,
                :offset,:planned,:cycle,:cavities,:target)
        """), dict(id=shift_id, import_id=import_id, machine=shift.machine_id, source_shift=shift.shift_id,
                  product=shift.product, start=shift.start, end=shift.end, offset=offset,
                  planned=shift.planned_seconds, cycle=shift.ideal_cycle_s, cavities=shift.active_cavities,
                  target=shift.target_good))
        _store_normalized(connection, bundle, shift_id)
    else:
        import_id, shift_id, imported_at = existing["import_id"], existing["shift_id"], existing["imported_at"]

    return {
        "import_id": str(import_id), "shift_id": str(shift_id), "machine_id": shift.machine_id,
        "source_shift_id": shift.shift_id, "bundle_sha256": bundle.bundle_sha256,
        "imported_at": _utc(imported_at), "created": created,
    }, created


def store_import(engine, bundle, actor_id):
    with engine.begin() as connection:
        _lock_machines(connection, [bundle.shift.machine_id])
        return _store_import(connection, bundle, actor_id)


def store_history_import(engine, history, actor_id):
    """Persist a validated batch, its exact originals, and shift projections together."""
    with engine.begin() as connection:
        if not _row(connection, """
            SELECT id FROM actors WHERE id=:actor AND is_active AND 'MAINTAINER'=ANY(roles) FOR SHARE
        """, actor=actor_id):
            raise PermissionError("Historical import requires an active MAINTAINER")
        # Lock sorted machines before checking conflicts against concurrent single-shift imports.
        _lock_machines(connection, (bundle.shift.machine_id for bundle in history.shifts))
        batch = _row(connection, """
            INSERT INTO history_import_batches (id,actor_id,bundle_sha256) VALUES (:id,:actor,:digest)
            ON CONFLICT (bundle_sha256) DO NOTHING RETURNING id, imported_at
        """, id=uuid4(), actor=actor_id, digest=history.bundle_sha256)
        created = batch is not None
        if not created:
            batch = _row(connection, """
                SELECT id,imported_at FROM history_import_batches WHERE bundle_sha256=:digest
            """, digest=history.bundle_sha256)
        batch_id = batch["id"]
        created_shifts = set()
        if created:
            connection.execute(text("""
                INSERT INTO history_import_files (batch_id,filename,sha256,content)
                VALUES (:batch,:name,:digest,:content)
            """), [dict(batch=batch_id, name=name, digest=source.sha256, content=source.content)
                   for name, source in history.original_files.items()])
            for bundle in history.shifts:
                result, shift_created = _store_import(connection, bundle, actor_id)
                shift_id = result["shift_id"]
                if shift_created:
                    connection.execute(text("""
                        UPDATE source_files SET source_kind='SHIFT_PROJECTION' WHERE import_id=:id
                    """), {"id": result["import_id"]})
                    created_shifts.add(shift_id)
                connection.execute(text("""
                    INSERT INTO history_import_shifts (batch_id,shift_id) VALUES (:batch,:shift)
                """), {"batch": batch_id, "shift": shift_id})

        shifts = _rows(connection, """
            SELECT s.id AS shift_id,s.machine_id,s.source_shift_id,i.id AS import_id,
                i.bundle_sha256,i.imported_at
            FROM history_import_shifts h JOIN shifts s ON s.id=h.shift_id
            JOIN imports i ON i.id=s.import_id WHERE h.batch_id=:batch
            ORDER BY s.start_at,s.machine_id,s.source_shift_id
        """, batch=batch_id)
        return {
            "batch_id": str(batch_id), "bundle_sha256": history.bundle_sha256,
            "imported_at": _utc(batch["imported_at"]), "created": created,
            "shifts": [{
                "shift_id": str(shift["shift_id"]), "import_id": str(shift["import_id"]),
                "machine_id": shift["machine_id"], "source_shift_id": shift["source_shift_id"],
                "bundle_sha256": shift["bundle_sha256"], "imported_at": _utc(shift["imported_at"]),
                "created": str(shift["shift_id"]) in created_shifts,
            } for shift in shifts],
        }, created


_SHIFT_QUERY = """
    SELECT s.* FROM shifts s JOIN imports i ON i.id = s.import_id
    WHERE (:maintainer OR (s.machine_id = 'TPA-01' AND s.source_shift_id = 'S01'
        AND i.bundle_sha256 = ANY(CAST(:public_digests AS text[])))
        OR (:demo_master AND s.machine_id = 'TPA-DEMO' AND s.source_shift_id = 'DEMO-INSUFFICIENT'
        AND i.bundle_sha256 = :demo_bundle))
"""
_METRIC_JOIN = """
    LEFT JOIN quality_summaries q ON q.shift_id = s.id
    LEFT JOIN LATERAL (
        SELECT
            COALESCE(sum(seconds) FILTER (WHERE kind = 'RUN'), 0)::bigint AS run_seconds,
            COALESCE(sum(seconds) FILTER (WHERE kind = 'STOP'), 0)::bigint AS stop_seconds,
            COALESCE(sum(seconds) FILTER (WHERE kind = 'BREAK'), 0)::bigint AS break_seconds,
            COALESCE(sum(seconds) FILTER (WHERE kind = 'NO_SIGNAL'), 0)::bigint AS unknown_seconds
        FROM (SELECT kind, floor(EXTRACT(EPOCH FROM end_at - start_at)) AS seconds
              FROM state_intervals WHERE shift_id = s.id) intervals
    ) duration ON true
"""
_REASON_FIELDS = {
    "BREAKDOWN": "breakdown_seconds", "CHANGEOVER": "changeover_seconds",
    "MATERIAL_WAIT": "material_wait_seconds", "OTHER": "other_seconds",
}


def _access(actor):
    digests = os.environ.get("PUBLIC_BUNDLE_SHA256", "")
    return {"maintainer": _role(actor, "MAINTAINER"),
            "public_digests": [digest.strip() for digest in digests.split(",") if digest.strip()],
            "demo_master": _role(actor, "MASTER") and os.environ.get("SHIFTLENS_GROQ_DEMO_FIXTURE_VISIBLE") == "1",
            "demo_bundle": FIXTURE_BUNDLE}


def _shift_scope(actor, history_scope):
    if history_scope is not None:
        return history_scope.shift_query, history_scope.parameters
    return _SHIFT_QUERY, _access(actor)


def _get_shift(connection, shift_id, actor):
    return _row(connection, _SHIFT_QUERY + " AND s.id = :id", id=shift_id, **_access(actor))


def _summary(shift):
    offset = shift["source_utc_offset_minutes"]
    planned = shift["planned_seconds"]
    return {
        "shift_id": str(shift["id"]), "source_shift_id": shift["source_shift_id"],
        "machine_id": shift["machine_id"], "product": shift["product"],
        "start_at": _local(shift["start_at"], offset), "end_at": _local(shift["end_at"], offset),
        "coverage_percent": display(ratio(planned - shift["unknown_seconds"], planned), 100),
    }


def list_shifts(engine, actor=None):
    with engine.connect() as connection:
        shifts = _rows(connection, f"""
            SELECT s.*, duration.unknown_seconds FROM ({_SHIFT_QUERY}) s
            {_METRIC_JOIN}
            ORDER BY s.start_at,s.id
        """, **_access(actor))
    return [_summary(shift) for shift in shifts]


def _metrics(shift, *, historical=False):
    return OeeResult(
        shift_seconds=_duration(shift["start_at"], shift["end_at"]), planned_seconds=shift["planned_seconds"],
        run_seconds=shift["run_seconds"], stop_seconds=shift["stop_seconds"], break_seconds=shift["break_seconds"],
        unknown_seconds=shift["unknown_seconds"], ideal_cycle_s=shift["ideal_cycle_s"],
        active_cavities=shift["active_cavities"], target_good=shift["target_good"], produced=shift["produced"],
        rejected=shift["rejected"], quality_scope=shift["scope"],
    ).to_api(historical=historical)


def list_history(engine, scope, *, machine_id, product, source_shift_id, start, end, limit, offset):
    criteria = {
        "machine_id": ("machine_id = :machine_id", machine_id),
        "product": ("product = :product", product),
        "source_shift_id": ("source_shift_id = :source_shift_id", source_shift_id),
        "start": ("start_at >= :start", start),
        "end": ("start_at < :end", end),
    }
    where = " AND ".join(clause for clause, value in criteria.values() if value is not None) or "true"
    parameters = {name: value for name, (_, value) in criteria.items() if value is not None}
    with engine.connect() as connection:
        rows = _rows(connection, f"""
            WITH matching AS (SELECT * FROM ({scope.shift_query}) visible WHERE {where})
            SELECT s.*, duration.*, q.scope, q.produced, q.rejected, stats.total
            FROM (SELECT count(*) AS total FROM matching) stats
            LEFT JOIN LATERAL (
                SELECT * FROM matching ORDER BY start_at,id LIMIT :limit OFFSET :offset
            ) s ON true
            {_METRIC_JOIN}
            ORDER BY s.start_at,s.id
        """, **scope.parameters, **parameters, limit=limit, offset=offset)
    items = []
    for row in rows:
        if row["id"] is None:
            continue
        values = _metrics(row, historical=True)
        items.append({**_summary(row), "metrics": values["metrics"],
                      "reject_rate_percent": values["production"]["reject_rate_percent"],
                      "quality_scope": row["scope"]})
    return {"items": items, "pagination": {"limit": limit, "offset": offset, "total": rows[0]["total"]}}


def _stop_rows(connection, shift_id):
    return _rows(connection, """
        SELECT e.id, e.shift_id, e.decision_version, s.record_id, s.start_at, s.end_at,
            d.category, d.comment, d.decided_at, d.actor_id
        FROM stop_events e JOIN state_intervals s ON s.id = e.state_interval_id
        LEFT JOIN stop_decisions d ON d.event_id = e.id AND d.version = e.decision_version
        WHERE e.shift_id = :id ORDER BY s.start_at,e.id
    """, id=shift_id)


def _downtime(connection, shift_id):
    result = dict.fromkeys([*_REASON_FIELDS.values(), "unresolved_seconds", "total_seconds"], 0)
    for row in _stop_rows(connection, shift_id):
        seconds = _duration(row["start_at"], row["end_at"])
        reason = _REASON_FIELDS.get(row["category"], "unresolved_seconds")
        result[reason] += seconds
        result["total_seconds"] += seconds
    return result


def read_shift(engine, shift_id, actor=None, *, history_scope=None):
    query, parameters = _shift_scope(actor, history_scope)
    with engine.connect() as connection:
        shift = _row(connection, f"""
            SELECT s.*, duration.*, q.scope, q.produced, q.rejected
            FROM ({query} AND s.id = :id) s
            {_METRIC_JOIN}
        """, id=shift_id, **parameters)
        if shift is None:
            return None
        result = {**_summary(shift), **_metrics(shift, historical=history_scope is not None)}
        if _role(actor, "MASTER"):
            result["downtime_by_reason"] = _downtime(connection, shift_id)
        return result


def read_timeline(engine, shift_id, actor=None, *, history_scope=None):
    query, parameters = _shift_scope(actor, history_scope)
    with engine.connect() as connection:
        shift = _row(connection, query + " AND s.id = :id", id=shift_id, **parameters)
        if shift is None:
            return None
        rows = _rows(connection, """
            SELECT s.id, s.record_id, s.kind, s.start_at, s.end_at, e.id AS event_id
            FROM state_intervals s LEFT JOIN stop_events e ON e.state_interval_id=s.id
            WHERE s.shift_id=:id ORDER BY s.start_at,s.id
        """, id=shift_id)
    offset = shift["source_utc_offset_minutes"]
    return [{
        "state_interval_id": str(row["id"]), "record_id": row["record_id"], "kind": row["kind"],
        "start_at": _local(row["start_at"], offset), "end_at": _local(row["end_at"], offset),
        "duration_seconds": _duration(row["start_at"], row["end_at"]),
        "event_id": str(row["event_id"]) if row["event_id"] else None,
    } for row in rows]


def read_slow_cycles(engine, shift_id, scope):
    from backend.app.oee.slow_cycles import find_slow_cycles

    with engine.connect() as connection:
        shift = _row(connection, scope.shift_query + " AND s.id = :id", id=shift_id, **scope.parameters)
        if shift is None:
            return None
        cycles = _rows(connection, """
            SELECT cycle_no,end_at,duration_s FROM cycles WHERE shift_id=:id ORDER BY cycle_no
        """, id=shift_id)
        run = _rows(connection, """
            SELECT start_at,end_at FROM state_intervals WHERE shift_id=:id AND kind='RUN' ORDER BY start_at
        """, id=shift_id)
    source_tz = timezone(timedelta(minutes=shift["source_utc_offset_minutes"]))
    intervals = find_slow_cycles(
        ((row["cycle_no"], row["end_at"].astimezone(source_tz), row["duration_s"]) for row in cycles),
        ((row["start_at"].astimezone(source_tz), row["end_at"].astimezone(source_tz)) for row in run),
        ideal_cycle_s=shift["ideal_cycle_s"], active_cavities=shift["active_cavities"],
    )
    return [interval.to_api() for interval in intervals]


def _decision(row):
    return {
        "version": row["decision_version"], "category": row["category"], "comment": row["comment"],
        "decided_at": _utc(row["decided_at"]), "actor_id": str(row["actor_id"]),
    } if row["category"] is not None else None


def _stop(row, offset, actor):
    result = {
        "event_id": str(row["id"]), "shift_id": str(row["shift_id"]), "state_record_id": row["record_id"],
        "start_at": _local(row["start_at"], offset), "end_at": _local(row["end_at"], offset),
        "duration_seconds": _duration(row["start_at"], row["end_at"]),
    }
    if _role(actor, "MASTER"):
        result.update(decision_version=row["decision_version"], current_decision=_decision(row))
    return result


def read_stops(engine, shift_id, actor=None):
    with engine.connect() as connection:
        shift = _get_shift(connection, shift_id, actor)
        if shift is None:
            return None
        return [_stop(row, shift["source_utc_offset_minutes"], actor)
                for row in _stop_rows(connection, shift_id)]


def _latest_analysis(connection, event_id, *, demo_only=False):
    run = _row(connection, """
        SELECT id, event_id, requested_provider, actual_provider, model, analyzed_at, prompt_version,
            result_origin, status, suggested_category, explanation, error_code
        FROM ai_analyses WHERE event_id=:id
          AND (NOT :demo_only OR (prompt_version=:demo_prompt AND result_origin='MODEL'))
        ORDER BY analyzed_at DESC,id LIMIT 1
    """, id=event_id, demo_only=demo_only, demo_prompt=DEMO_PROMPT_VERSION)
    if run is None:
        return None
    links = _rows(connection, "SELECT record_id,use_kind FROM ai_evidence WHERE analysis_id=:id ORDER BY record_id",
                  id=run["id"])
    result = dict(run)
    result.pop("id")
    result.update(
        analysis_id=str(run["id"]), event_id=str(run["event_id"]), analyzed_at=_utc(run["analyzed_at"]),
        evidence_ids=[link["record_id"] for link in links if link["use_kind"] == "CITED"],
        input_evidence_ids=[link["record_id"] for link in links if link["use_kind"] == "INPUT"],
        requires_review=run["status"] != "SUGGESTED",
    )
    attach_demo_citations(connection, result)
    return result


def read_stop(engine, event_id, actor=None):
    with engine.connect() as connection:
        event = _row(connection, "SELECT shift_id FROM stop_events WHERE id=:id", id=event_id)
        shift = _get_shift(connection, event["shift_id"], actor) if event is not None else None
        if shift is None:
            return None
        row = next(row for row in _stop_rows(connection, shift["id"]) if str(row["id"]) == str(event_id))
        offset = shift["source_utc_offset_minutes"]
        result = _stop(row, offset, actor)
        result["evidence"] = read_evidence(connection, event_id, offset, _local)
        if _role(actor, "MASTER"):
            result["latest_analysis"] = _latest_analysis(connection, event_id)
            if os.environ.get("SHIFTLENS_GROQ_DEMO_FIXTURE_VISIBLE") == "1":
                result["latest_demo_analysis"] = _latest_analysis(connection, event_id, demo_only=True)
        return result


def write_decision(engine, event_id, actor, category, comment, expected_version):
    if not _role(actor, "MASTER"):
        return None
    with engine.begin() as connection:
        event = _row(connection, """
            SELECT shift_id,decision_version FROM stop_events WHERE id=:id FOR UPDATE
        """, id=event_id)
        if event is None or _get_shift(connection, event["shift_id"], actor) is None:
            return None
        if event["decision_version"] != expected_version:
            raise DecisionConflict(event["decision_version"])
        version = expected_version + 1
        decision = _row(connection, """
            INSERT INTO stop_decisions (event_id,version,actor_id,category,comment)
            VALUES (:id,:version,:actor,:category,:comment)
            RETURNING version AS decision_version,actor_id,category,comment,decided_at
        """, id=event_id, version=version, actor=actor["id"], category=category, comment=comment)
        connection.execute(text("UPDATE stop_events SET decision_version=:version WHERE id=:id"),
                           dict(id=event_id, version=version))
        return {
            "event_id": str(event_id), "decision": _decision(decision),
            "downtime_by_reason": _downtime(connection, event["shift_id"]),
        }
