from datetime import datetime, timedelta

from backend.app import groq_demo


def test_acceptance_window_is_contract_bound_and_preserves_jury_window():
    before = datetime.fromisoformat("2026-12-01T10:00:00+05:00")
    old = "1023c5570983c0ab688ba38eaf0de2efb44df18b98fa0145c8dcd1ffd607a8ea"
    new = "f" * 64
    old_window = groq_demo.quota_window("acceptance", before, old)
    new_window = groq_demo.quota_window("acceptance", before, new)
    assert old_window and new_window and old_window != new_window
    assert max(len(old_window), len(new_window)) <= 64
    assert groq_demo.quota_window("acceptance", before, "garbage") is None
    assert groq_demo.quota_window("acceptance", before + timedelta(days=1), new) is None
    assert groq_demo.quota_window("jury", before + timedelta(days=1), old) == \
        groq_demo.quota_window("jury", before + timedelta(days=1), new)

def test_frozen_synthetic_conflict_wire_and_expected_review(monkeypatch):
    import asyncio
    import json
    from pathlib import Path
    from uuid import UUID

    import httpx2
    from backend.app import analysis
    from backend.app.imports import load_shift

    fixture = load_shift(Path("tests/fixtures/admission-conflict"))
    assert fixture.bundle_sha256 == "bba161193eac8f05f6ecef206b57ebec2be03087b99e0d8e918995ac815020ca"
    stop, = fixture.stop_matches
    assert stop.state.record_id == "QA-CONFLICT-D0"
    payload, aliases = analysis.evidence_payload(UUID(int=1), [
        {"evidence_id": item.record_id, "kind": item.kind, "text": item.text} for item in stop.evidence
    ])
    assert set(aliases.values()) == {"QA-C0", "QA-N0"}
    prompt = analysis.load_prompt(demo=True)
    assert prompt is not None
    requests = []

    def receive(request):
        requests.append(analysis.request_reserve(request))
        wire = json.loads(request.content)
        assert json.loads(wire["messages"][1]["content"]) == payload
        result = {"status": "NEEDS_REVIEW", "suggested_category": None,
                  "requires_review": True, "evidence_ids": list(aliases)}
        return httpx2.Response(200, json={"model": analysis.MODEL, "choices": [{
            "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(result)}
        }]})

    monkeypatch.setattr(analysis.httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(receive))
    budget = analysis.Budget("offline-technical-placeholder", "synthetic-only", 1, 5542,
                             datetime.now().astimezone() + timedelta(minutes=1), demo=True)
    response = asyncio.run(analysis._groq_request(payload, prompt, budget))
    result = analysis.validate_reply(response, payload, budget.key, demo=True)
    assert requests == [5542]
    assert result.status == "NEEDS_REVIEW" and result.suggested_category is None and result.requires_review
    assert set(result.evidence_ids) == set(aliases)
    assert stop.state.record_id not in groq_demo.EVENTS
