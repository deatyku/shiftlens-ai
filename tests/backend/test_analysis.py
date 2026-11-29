import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text

from test_http_import import db, bundle


SOURCE_TYPES = {"message": "CONTROLLER_MESSAGE", "note": "SUPERVISOR_NOTE"}


def result(event_id, **changes):
    return {
        "event_id": str(event_id),
        "suggested_category": "BREAKDOWN",
        "status": "SUGGESTED",
        "explanation": "Неисправность указана в обеих записях.",
        "evidence_ids": ["message", "note"],
        "requires_review": False,
        **changes,
    }


@pytest.mark.parametrize("change", [
    {"unexpected": "private"},
    {"evidence_ids": ["message", "foreign"]},
    {"evidence_ids": ["message", "message"]},
    {"evidence_ids": ["message"]},
    {"status": "NEEDS_REVIEW"},
    {"requires_review": "false"},
    {"explanation": " "},
])
def test_schema_rejects_bad_or_incomplete_evidence(change):
    from backend.app.analysis import InvalidAnalysis, validate_result

    event = uuid4()
    with pytest.raises(InvalidAnalysis):
        validate_result(json.dumps(result(event, **change)), event, SOURCE_TYPES)


def test_needs_review_has_no_category_and_checks_event():
    from backend.app.analysis import InvalidAnalysis, validate_result

    event = uuid4()
    model = result(event, status="NEEDS_REVIEW", suggested_category=None, requires_review=True)
    validated = validate_result(json.dumps(model), event, SOURCE_TYPES)
    assert validated.status == "NEEDS_REVIEW" and validated.suggested_category is None
    with pytest.raises(InvalidAnalysis):
        validate_result(json.dumps(model), uuid4(), SOURCE_TYPES)


def test_explanation_limit_and_source_type_coverage():
    from backend.app.analysis import InvalidAnalysis, validate_result

    event = uuid4()
    single = result(event, evidence_ids=["message"], explanation="я" * 1000)
    assert validate_result(json.dumps(single), event, {"message": "CONTROLLER_MESSAGE"}).evidence_ids == ["message"]
    sources = {**SOURCE_TYPES, "another-note": "SUPERVISOR_NOTE"}
    multiple = result(event, evidence_ids=["message", "another-note"])
    assert validate_result(json.dumps(multiple), event, sources).evidence_ids == ["message", "another-note"]
    with pytest.raises(InvalidAnalysis):
        validate_result(json.dumps({**single, "explanation": "я" * 1001}), event, {"message": "CONTROLLER_MESSAGE"})
    with pytest.raises(InvalidAnalysis):
        validate_result(json.dumps({**multiple, "evidence_ids": ["note", "another-note"]}), event, sources)


def test_real_transport_defaults_to_closed(monkeypatch):
    from backend.app.analysis import admission_id, budget_from_environment

    monkeypatch.setenv("GROQ_API_KEY", "synthetic_local_test_key")
    monkeypatch.setenv("SHIFTLENS_GROQ_ADMISSION", admission_id("a" * 64))
    monkeypatch.delenv("SHIFTLENS_GROQ_FREE_CONFIRMED", raising=False)
    assert budget_from_environment() is None


@pytest.fixture
def stop(db, bundle, monkeypatch):
    from backend.app.groq_quota import reconcile
    from backend.app.imports import load_shift_files
    from backend.app.persistence import lookup_actor, read_stops, store_import

    maintainer = lookup_actor(db, "local-test-maintainer")
    master = lookup_actor(db, "local-test-master")
    shift = load_shift_files({name: data for name, data, _ in bundle.values()})
    imported, _ = store_import(db, shift, maintainer["id"])
    with db.begin() as connection:
        reconcile(connection, operator="fixture", window="synthetic-window", confirmed_rpm=30,
                  remaining_requests=1000, remaining_tokens=200_000, reference="fixture-receipt")
    monkeypatch.setenv("PUBLIC_BUNDLE_SHA256", imported["bundle_sha256"])
    return read_stops(db, imported["shift_id"], master)[0], master


def test_default_unavailable_and_repeat_are_separate_from_decisions(db, stop, monkeypatch):
    from backend.app.analysis import analyze
    from backend.app.persistence import read_stop

    item, actor = stop
    event = item["event_id"]
    replay_id = uuid4()
    monkeypatch.delenv("SHIFTLENS_GROQ_ADMISSION", raising=False)
    first = analyze(db, event, actor, replay_id)
    assert first["status"] == "PROVIDER_UNAVAILABLE"
    assert first["result_origin"] == "SYSTEM"
    assert not first["input_evidence_ids"] and not first["evidence_ids"]
    assert analyze(db, event, actor, replay_id) == first
    saved = read_stop(db, event, actor)
    assert saved["latest_analysis"] == first
    assert saved["decision_version"] == 0


def test_no_evidence_is_a_system_review_without_a_provider_call(db, stop, monkeypatch):
    from backend.app import analysis

    item, actor = stop
    event = item["event_id"]
    with db.begin() as connection:
        connection.execute(text("DELETE FROM stop_evidence WHERE event_id = :id"), {"id": event})
    approve(monkeypatch)

    async def unexpected_call(*_args):
        pytest.fail("An empty input must not invoke the Groq transport")

    monkeypatch.setattr(analysis, "_groq_request", unexpected_call)
    response = analysis.analyze(db, event, actor)
    assert response["status"] == "NEEDS_REVIEW"
    assert response["suggested_category"] is None and response["requires_review"]
    assert response["result_origin"] == "SYSTEM"
    assert response["actual_provider"] is None and not response["input_evidence_ids"]


def approve(monkeypatch, calls=1):
    from backend.app import analysis

    report = "a" * 64
    monkeypatch.setattr(analysis, "APPROVED_REPORT_SHA256", report)
    monkeypatch.setenv("SHIFTLENS_GROQ_ADMISSION", analysis.admission_id(report))
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_CONFIRMED", "1")
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_WINDOW", "synthetic-window")
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_UNTIL", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_RPD", str(calls))
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_RPM", "30")
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_TPD", "12000")
    monkeypatch.setenv("GROQ_API_KEY", "synthetic_local_test_key")
    monkeypatch.setattr(analysis, "cloud_allowed", lambda *_args: True)


def test_mock_candidate_validation_and_quota_are_durable(db, stop, monkeypatch):
    from backend.app.analysis import AnalysisQuotaExceeded, ProviderReply, analyze
    from backend.app.persistence import read_stop

    item, actor = stop
    event = item["event_id"]
    evidence = read_stop(db, event, actor)["evidence"]
    approve(monkeypatch)
    calls = []

    def synthetic(payload, _prompt, _budget):
        calls.append(payload)
        assert set(payload) == {"event_id", "evidence"}
        assert payload["event_id"] != str(event)
        assert len(payload["evidence"]) == 2
        assert {e["source_type"] for e in payload["evidence"]} == {"CONTROLLER_MESSAGE", "SUPERVISOR_NOTE"}
        assert all(set(e) == {"evidence_id", "source_type", "text"} for e in payload["evidence"])
        ids = [e["evidence_id"] for e in payload["evidence"]]
        return ProviderReply(json.dumps(result(payload["event_id"], evidence_ids=ids)), "openai/gpt-oss-20b")

    key = uuid4()
    first = analyze(db, event, actor, key, provider=synthetic)
    assert first["status"] == "SUGGESTED" and first["result_origin"] == "MODEL"
    assert len(evidence) == 2
    assert set(first["evidence_ids"]) == {e["evidence_id"] for e in evidence}
    assert first["prompt_version"] == "groq-product-evidence-v1"
    assert analyze(db, event, actor, key, provider=synthetic) == first
    with pytest.raises(AnalysisQuotaExceeded):
        analyze(db, event, actor, uuid4(), provider=synthetic)
    assert len(calls) == 1


def test_provider_429_stops_new_requests_until_reconciliation(db, stop, monkeypatch):
    from backend.app.analysis import AnalysisQuotaExceeded, ProviderFailure, analyze

    item, actor = stop
    event = item["event_id"]
    approve(monkeypatch, calls=3)
    calls = []

    def limited(*_args):
        calls.append(True)
        raise ProviderFailure("PROVIDER_RATE_LIMIT")

    initial = analyze(db, event, actor, provider=limited)
    assert initial["status"] == "PROVIDER_UNAVAILABLE"
    assert initial["error_code"] == "PROVIDER_RATE_LIMIT"
    assert initial["input_evidence_ids"] and not initial["evidence_ids"]
    with pytest.raises(AnalysisQuotaExceeded):
        analyze(db, event, actor, provider=limited)
    assert len(calls) == 1


def test_interrupted_request_is_not_sent_again(db, stop, monkeypatch):
    from backend.app.analysis import AnalysisQuotaExceeded, analyze

    item, actor = stop
    event = item["event_id"]
    approve(monkeypatch, calls=3)
    calls = []

    def interrupt(*_args):
        calls.append(True)
        raise KeyboardInterrupt

    request_key = uuid4()
    with pytest.raises(KeyboardInterrupt):
        analyze(db, event, actor, request_key, provider=interrupt)
    with db.begin() as connection:
        connection.execute(text("UPDATE groq_quota_attempts SET "
                                "created_at=now()-interval '1 minute', dispatched_at=now()-interval '1 minute'"))
    replay = analyze(db, event, actor, request_key, provider=interrupt)
    assert replay["error_code"] == "ANALYSIS_INTERRUPTED"
    with pytest.raises(AnalysisQuotaExceeded):
        analyze(db, event, actor, provider=interrupt)
    assert len(calls) == 1


@pytest.mark.parametrize("failure, state, code", [
    ("http-429", "COMPLETED", "PROVIDER_RATE_LIMIT"),
    ("timeout", "UNKNOWN", "PROVIDER_TIMEOUT"),
    ("transport", "UNKNOWN", "PROVIDER_TRANSPORT_ERROR"),
])
def test_wire_failure_blocks_the_shared_quota_across_window_renames(db, stop, monkeypatch, failure, state, code):
    import httpx2

    from backend.app import analysis

    approve(monkeypatch, calls=3)
    item, actor = stop
    event = item["event_id"]
    sent = []

    def transport(request):
        sent.append(request)
        assert request.url.host == "api.groq.com"
        if failure == "timeout":
            raise httpx2.ReadTimeout("synthetic after dispatch", request=request)
        if failure == "transport":
            raise httpx2.ReadError("synthetic after dispatch", request=request)
        return httpx2.Response(429)

    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(transport))
    key = uuid4()
    first = analysis.analyze(db, event, actor, key)
    assert first["error_code"] == code
    with db.connect() as connection:
        attempt = connection.execute(text("SELECT state, reserved_tokens FROM groq_quota_attempts")).one()
    assert attempt == (state, analysis.request_reserve(sent[0]))
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_WINDOW", "renamed-without-reconciliation")
    assert analysis.analyze(db, event, actor, key) == first
    with pytest.raises(analysis.AnalysisQuotaExceeded):
        analysis.analyze(db, event, actor, uuid4())
    assert len(sent) == 1


def test_budget_and_public_access_do_not_authorize_cloud_transfer(db, stop, monkeypatch):
    from backend.app import analysis, groq_access

    approve(monkeypatch)
    monkeypatch.setattr(analysis, "cloud_allowed", groq_access.cloud_allowed)
    monkeypatch.delenv("SHIFTLENS_GROQ_CLOUD_GRANTS", raising=False)
    item, actor = stop

    def forbidden(*_args):
        pytest.fail("A visible bundle without an explicit cloud grant reached transport")

    blocked = analysis.analyze(db, item["event_id"], actor, provider=forbidden)
    assert blocked["error_code"] == "CLOUD_TRANSFER_NOT_ALLOWED"
    assert blocked["input_evidence_ids"] == []
    with db.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM groq_quota_attempts")) == 0


def test_lost_result_and_parallel_replay_never_resend(db, stop, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from backend.app import analysis

    approve(monkeypatch, calls=3)
    item, actor = stop
    event, key = item["event_id"], uuid4()
    dispatched, release = Event(), Event()
    calls = []

    def answer(payload, _prompt, _budget):
        calls.append(payload["event_id"])
        dispatched.set()
        assert release.wait(5)
        citations = [row["evidence_id"] for row in payload["evidence"]]
        return analysis.ProviderReply(json.dumps(result(payload["event_id"], evidence_ids=citations)), analysis.MODEL)

    def fail_write(*_args, **_kwargs):
        raise RuntimeError("synthetic loss of result before commit")

    with monkeypatch.context() as isolated, ThreadPoolExecutor(max_workers=1) as worker:
        isolated.setattr(analysis, "_complete", fail_write)
        pending = worker.submit(analysis.analyze, db, event, actor, key, provider=answer)
        try:
            assert dispatched.wait(5)
            for duplicate in (key, uuid4()):
                with pytest.raises(analysis.AnalysisBusy):
                    analysis.analyze(db, event, actor, duplicate, provider=answer)
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="synthetic loss"):
            pending.result(timeout=5)
    with db.begin() as connection:
        assert connection.scalar(text("SELECT state FROM groq_quota_attempts")) == "DISPATCHING"
        connection.execute(text("UPDATE groq_quota_attempts SET "
                                "created_at=now()-interval '1 minute', dispatched_at=now()-interval '1 minute'"))
    assert analysis.analyze(db, event, actor, key, provider=answer)["error_code"] == "ANALYSIS_INTERRUPTED"
    with pytest.raises(analysis.AnalysisQuotaExceeded):
        analysis.analyze(db, event, actor, uuid4(), provider=answer)
    assert len(calls) == 1


def test_escaped_credential_is_not_persisted_from_model_reply(db, stop, monkeypatch):
    from backend.app.analysis import ProviderReply, analyze

    item, actor = stop
    approve(monkeypatch)

    def synthetic(payload, _prompt, budget):
        ids = [e["evidence_id"] for e in payload["evidence"]]
        body = json.dumps(result(payload["event_id"], evidence_ids=ids, explanation=budget.key))
        body = body.replace("synthetic", "\\u0073ynthetic")
        assert budget.key not in body
        return ProviderReply(body, "openai/gpt-oss-20b")

    response = analyze(db, item["event_id"], actor, provider=synthetic)
    assert response["status"] == "INVALID_RESPONSE" and response["explanation"] is None
