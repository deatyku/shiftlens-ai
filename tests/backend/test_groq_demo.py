from datetime import datetime, timedelta
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app import groq_demo
from test_http_import import auth, bundle, db


def test_demo_release_uses_separate_durable_daily_windows():
    day2 = datetime.fromisoformat("2026-12-02T10:00+05:00")
    day3 = day2 + timedelta(days=1)
    assert groq_demo.quota_window("jury", day2) == "groq-demo-evidence-v2-20261202"
    assert groq_demo.quota_window("jury", day3) == "groq-demo-evidence-v2-20261203"
    assert groq_demo.quota_window("jury", day2 + timedelta(days=2)) is None
    assert groq_demo.quota_window("acceptance", day2) is None
    contract = "0" * 64
    assert groq_demo.quota_window("acceptance", day2 - timedelta(days=1), contract) == groq_demo.acceptance_window(contract)


def test_demo_uses_real_stop_workflow_and_separate_admission(db, bundle, monkeypatch, tmp_path):
    from backend.app import analysis, groq_access, groq_quota, persistence
    from backend.app.imports import load_shift, load_shift_files
    from backend.app.main import app

    maintainer = persistence.lookup_actor(db, "local-test-maintainer")
    s01 = load_shift_files({name: data for name, data, _ in bundle.values()})
    fixture = load_shift(Path("docs/demo-fixture"))
    assert (s01.bundle_sha256, fixture.bundle_sha256) == (groq_demo.S01_BUNDLE, groq_demo.FIXTURE_BUNDLE)
    s01_id = persistence.store_import(db, s01, maintainer["id"])[0]["shift_id"]
    fixture_id = persistence.store_import(db, fixture, maintainer["id"])[0]["shift_id"]
    current = datetime.fromisoformat("2026-11-30T10:00:00+05:00")

    class DemoClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current.astimezone(tz) if tz else current

    for module in (analysis, groq_access, groq_quota, groq_demo):
        monkeypatch.setattr(module, "datetime", DemoClock)
    monkeypatch.setenv("PUBLIC_BUNDLE_SHA256", s01.bundle_sha256)
    monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_FIXTURE_VISIBLE", "1")
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_CONFIRMED", "1")
    monkeypatch.setenv("GROQ_API_KEY", "offline-demo-test-key")
    monkeypatch.setenv(groq_access.CLOUD_GRANTS_ENV, json.dumps([
        {"bundle_sha256": digest, "provider": "groq", "model": analysis.MODEL,
         "purpose": groq_demo.PURPOSE, "approved_by": "test-owner", "expires_at": "2026-12-04T00:00:00+05:00"}
        for digest in (s01.bundle_sha256, fixture.bundle_sha256)
    ]))
    contract = groq_demo.fingerprint(analysis.admission_id("0" * 64))
    permit_file = tmp_path / "permit.json"
    monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_PERMIT", str(permit_file))
    stage_file = tmp_path / "stage.json"
    monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_STAGE", str(stage_file))

    def arm(record):
        stage_file.write_text(json.dumps({"event": record, "permit_sha256": sha256(permit_file.read_bytes()).hexdigest()}))

    def permit(stage, events, acceptance=None, contract_value=contract):
        raw = json.dumps({"purpose": groq_demo.PURPOSE, "stage": stage, "contract_sha256": contract_value,
                          "approved_by": "test-owner", "starts_at": current.isoformat(),
                          "expires_at": (current + timedelta(hours=1)).isoformat(),
                          "events": events, "acceptance_sha256": acceptance}).encode()
        permit_file.write_bytes(raw)
        monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_PERMIT_SHA256", sha256(raw).hexdigest())
        monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_USAGE_AT", current.isoformat())
        monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_USAGE_REF", "test-console-snapshot")

    calls = []

    def mock_groq(request):
        calls.append(analysis.request_reserve(request))
        wire = json.loads(request.content)
        payload = json.loads(wire["messages"][1]["content"])
        source = payload["evidence"][0]["text"]
        category = ("BREAKDOWN" if "давления" in source else
                    "MATERIAL_WAIT" if "бункере" in source else None)
        result = {"suggested_category": category, "status": "SUGGESTED" if category else "NEEDS_REVIEW",
                  "requires_review": category is None,
                  "evidence_ids": [row["evidence_id"] for row in payload["evidence"]]}
        return httpx2.Response(200, json={"model": analysis.MODEL, "choices": [{
            "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(result)}
        }]})

    monkeypatch.setattr(analysis.httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(mock_groq))
    master = auth("master")
    shift = f"/api/v1/shifts/{s01_id}"
    fixture_shift = f"/api/v1/shifts/{fixture_id}"
    with TestClient(app) as client:
        before = client.get(shift, headers=master).json()
        first, second = client.get(shift + "/stop-events", headers=master).json()["items"]
        assert client.get(fixture_shift).status_code == 404
        unclear = client.get(fixture_shift + "/stop-events", headers=master).json()["items"][0]

        def event(stop):
            return f"/api/v1/stop-events/{stop['event_id']}"

        def ask(stop, headers=master, demo=True):
            return client.post(event(stop) + "/analyses" + ("?demo=true" if demo else ""), headers=headers)

        permit("acceptance", ["S01-D0"])
        assert ask(first, auth()).status_code == 403
        assert ask(second).status_code == 403
        assert ask(first, demo=False).json()["error_code"] == "PROVIDER_DISABLED"
        assert calls == []
        old_contract = "6ac828e602466e0b365d8784b9ce11998f533907b9f159066bd0c8c05d68d490"
        assert contract != old_contract
        permit("acceptance", list(groq_demo.EVENTS), contract_value=old_contract)
        arm("S01-D0")
        assert ask(first).status_code == 403 and calls == []
        stage_file.unlink()

        permit("acceptance", list(groq_demo.EVENTS))
        assert ask(first).status_code == 403 and calls == []
        arm("S01-D0")
        old_id, old_request = uuid4(), uuid4()
        with db.begin() as conn:
            first_id = first["event_id"]
            actor_id = persistence.lookup_actor(db, "local-test-master")["id"]
            old = {"analysis": old_id, "request": old_request, "event": first_id, "actor": actor_id,
                   "key": uuid4(), "model": analysis.MODEL, "prompt": groq_demo.PROMPT_VERSION,
                   "reason": "DEMO:" + "6ac828e602466e0b365d8784b9ce11998f533907b9f159066bd0c8c05d68d490" + ":accepted"}
            conn.execute(text("""
                INSERT INTO ai_analyses (id,event_id,actor_id,requested_provider,actual_provider,model,
                    analyzed_at,prompt_version,result_origin,status,suggested_category,explanation)
                VALUES (:analysis,:event,:actor,'groq','groq',:model,now(),:prompt,'MODEL','SUGGESTED','BREAKDOWN','')
            """), old)
            conn.execute(text("""
                INSERT INTO analysis_requests (id,event_id,actor_id,idempotency_key,analysis_id,quota_window,reserved_tokens)
                VALUES (:request,:event,:actor,:key,:analysis,'groq-demo-evidence-v2-acceptance',5396)
            """), old)
            conn.execute(text("""
                INSERT INTO groq_quota_attempts (id,quota_window,reserved_tokens,state,
                    created_at,dispatched_at,finished_at,reason)
                VALUES (:request,'groq-demo-evidence-v2-acceptance',5396,'COMPLETED',now(),now(),now(),:reason)
            """), old)
        assert ask(first).status_code == 429 and calls == []
        with db.begin() as conn:
            conn.execute(text("""UPDATE groq_quota_attempts SET created_at=now()-interval '2 minutes',
                              dispatched_at=now()-interval '2 minutes' WHERE id=:id"""), {"id": old_request})
        result = ask(first)
        assert result.status_code == 201, result.text
        accepted = [result.json()]
        assert accepted[0]["analysis_id"] != str(old_id)
        assert result.json()["suggested_category"] == "BREAKDOWN"
        assert result.json()["actual_provider"] == "groq"
        assert ask(first).json()["reused"] is True and calls == [5396]
        opened = client.get(event(first), headers=master).json()
        assert opened["latest_analysis"]["analysis_id"] == accepted[0]["analysis_id"]
        expected_cites = [{"evidence_id": row["evidence_id"], "kind": row["kind"], "text": row["text"]}
                          for row in sorted(opened["evidence"], key=lambda row: row["evidence_id"])]
        assert accepted[0]["explanation"] is None and accepted[0]["cited_evidence"] == expected_cites
        assert opened["latest_demo_analysis"]["cited_evidence"] == expected_cites
        assert client.get(event(first), headers=master).json()["current_decision"] is None
        assert ask(second).status_code == 403
        arm("S01-D2")
        assert ask(second).status_code == 429
        overflow = uuid4()
        with db.begin() as conn:
            conn.exec_driver_sql("UPDATE groq_quota_attempts SET created_at=now()-interval '2 minutes', dispatched_at=now()-interval '2 minutes'")
            conn.execute(text("""INSERT INTO groq_quota_attempts
                (id,quota_window,reserved_tokens,state,created_at,finished_at)
                VALUES (:id,'older-shared-quota',:reserve,'COMPLETED',now()-interval '2 minutes',now())"""),
                {"id": overflow, "reserve": 200_000 - 5396})
        assert ask(second).status_code == 429 and calls == [5396]
        with db.begin() as conn:
            conn.execute(text("DELETE FROM groq_quota_attempts WHERE id=:id"), {"id": overflow})
        second_result = ask(second)
        assert second_result.status_code == 201, second_result.text
        accepted.append(second_result.json())
        assert second_result.json()["suggested_category"] == "MATERIAL_WAIT"
        with db.begin() as conn:
            conn.exec_driver_sql("UPDATE groq_quota_attempts SET created_at=now()-interval '2 minutes', dispatched_at=now()-interval '2 minutes'")
        arm("DEMO-D0")
        uncertain = ask(unclear)
        assert uncertain.status_code == 201, uncertain.text
        accepted.append(uncertain.json())
        assert uncertain.json()["status"] == "NEEDS_REVIEW"
        assert uncertain.json()["suggested_category"] is None and uncertain.json()["requires_review"]
        assert calls == [5396, 5363, 5270]
        assert client.get(shift, headers=master).json() == before
        details = client.get(event(first), headers=master).json()
        assert details["duration_seconds"] == first["duration_seconds"]
        assert client.put(event(first) + "/decision", headers=master, json={
            "category": "BREAKDOWN", "expected_version": 0
        }).status_code == 200
        after = client.get(shift, headers=master).json()
        assert after["metrics"] == before["metrics"] and after["time"] == before["time"]
        assert client.get(event(first), headers=master).json()["current_decision"]["category"] == "BREAKDOWN"

        with db.begin() as conn:
            conn.exec_driver_sql("UPDATE groq_quota_attempts SET created_at=now()-interval '2 minutes', dispatched_at=now()-interval '2 minutes'")
        budget = analysis.Budget("synthetic", groq_demo.acceptance_window(contract), 3, 16029,
                                 current + timedelta(minutes=10), demo=True)
        for capped in (replace(budget, tokens=200000), replace(budget, requests=4)):
            with pytest.raises(analysis.AnalysisQuotaExceeded), db.begin() as conn:
                groq_quota.reserve(conn, uuid4(), capped, 1)
        current += timedelta(hours=1)
        assert ask(first).status_code == 403 and calls == [5396, 5363, 5270]
        with db.begin() as conn:
            assert conn.scalar(text("SELECT analysis_id FROM analysis_requests WHERE id=:id"),
                               {"id": old_request}) == old_id

        current = datetime.fromisoformat("2026-12-02T10:00:00+05:00")
        permit("jury", list(groq_demo.EVENTS))
        assert ask(first).status_code == 403
        acceptance_file = tmp_path / "acceptance.json"
        acceptance = json.dumps({"contract_sha256": contract, "accepted_by": "test-owner", "amount_kzt": "0",
                                 "checks": dict.fromkeys(groq_demo.ACCEPTANCE_CHECKS, True),
                                 "analysis_ids": [result["analysis_id"] for result in accepted]}).encode()
        monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_ACCEPTANCE", str(acceptance_file))
        forged = json.loads(acceptance)
        forged["analysis_ids"][0] = str(old_id)
        substituted = json.dumps(forged).encode()
        acceptance_file.write_bytes(substituted)
        permit("jury", list(groq_demo.EVENTS), sha256(substituted).hexdigest())
        assert ask(first).status_code == 403 and calls == [5396, 5363, 5270]
        acceptance_file.write_bytes(acceptance)
        permit("jury", list(groq_demo.EVENTS), sha256(acceptance).hexdigest())
        with db.begin() as conn:
            conn.exec_driver_sql("UPDATE groq_quota_attempts SET created_at=now()-interval '2 minutes', dispatched_at=now()-interval '2 minutes'")
        jury = ask(first)
        assert jury.status_code == 201, jury.text
        assert jury.json()["analysis_id"] != accepted[0]["analysis_id"]
        assert calls == [5396, 5363, 5270, 5396]

        current = datetime.fromisoformat("2026-12-03T10:00:00+05:00")
        permit("jury", list(groq_demo.EVENTS), sha256(acceptance).hexdigest())
        with db.begin() as conn:
            conn.exec_driver_sql("UPDATE groq_quota_attempts SET created_at=now()-interval '2 minutes', dispatched_at=now()-interval '2 minutes'")

        async def rate_limited(*_args):
            raise analysis.ProviderFailure("PROVIDER_RATE_LIMIT")

        monkeypatch.setattr(analysis, "_groq_request", rate_limited)
        limited = ask(first)
        assert limited.status_code == 201 and limited.json()["error_code"] == "PROVIDER_RATE_LIMIT"
        assert ask(second).status_code == 429
        saved = client.get(event(first), headers=master).json()
        assert saved["latest_analysis"]["error_code"] == "PROVIDER_RATE_LIMIT"
        assert saved["latest_demo_analysis"]["analysis_id"] == jury.json()["analysis_id"]
        assert "latest_demo_analysis" not in client.get(event(first)).json()
