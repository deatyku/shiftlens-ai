"""Store and retrieve the event-bound evidence projection."""

from uuid import uuid4

from sqlalchemy import text
from backend.app.groq_demo import PROMPT_VERSION


def store_evidence(connection, bundle, shift_id, intervals):
    sources = bundle.messages + bundle.notes
    if sources:
        connection.execute(text("""
            INSERT INTO source_evidence (shift_id,record_id,kind,message_at,start_at,end_at,body)
            VALUES (:shift,:record,:kind,:message_at,:start,:end,:body)
        """), [dict(shift=shift_id, record=item.record_id, kind=item.kind, message_at=item.message_at,
                   start=item.start, end=item.end, body=item.text) for item in sources])
    for stop in bundle.stop_matches:
        event_id = uuid4()
        connection.execute(text("""
            INSERT INTO stop_events (id,shift_id,state_interval_id) VALUES (:id,:shift,:state)
        """), dict(id=event_id, shift=shift_id, state=intervals[stop.state.record_id]))
        if stop.evidence:
            connection.execute(text("""
                INSERT INTO stop_evidence (event_id,shift_id,record_id) VALUES (:id,:shift,:record)
            """), [dict(id=event_id, shift=shift_id, record=item.record_id) for item in stop.evidence])


def read_evidence(connection, event_id, offset, local_time):
    evidence = connection.execute(text("""
        SELECT r.record_id, r.kind, r.body, r.message_at, r.start_at, r.end_at,
            (SELECT count(*) FROM stop_evidence other
             WHERE other.shift_id = r.shift_id AND other.record_id = r.record_id) AS matched_stop_count
        FROM stop_evidence e JOIN source_evidence r ON r.shift_id=e.shift_id AND r.record_id=e.record_id
        WHERE e.event_id=:id ORDER BY COALESCE(r.message_at,r.start_at),r.record_id ASC
    """), {"id": event_id}).mappings()
    return [{
        "evidence_id": item["record_id"], "kind": item["kind"], "text": item["body"],
        "message_at": local_time(item["message_at"], offset), "start_at": local_time(item["start_at"], offset),
        "end_at": local_time(item["end_at"], offset), "matched_stop_count": item["matched_stop_count"],
    } for item in evidence]


def attach_demo_citations(connection, result):
    if result["prompt_version"] != PROMPT_VERSION:
        return
    result["explanation"] = None
    result["cited_evidence"] = [dict(row) for row in connection.execute(text("""
        SELECT r.record_id AS evidence_id, r.kind, r.body AS text
        FROM stop_evidence e JOIN source_evidence r ON r.shift_id=e.shift_id AND r.record_id=e.record_id
        WHERE e.event_id=:event AND r.record_id=ANY(:ids) ORDER BY r.record_id
    """), {"event": result["event_id"], "ids": result["evidence_ids"]}).mappings()]
