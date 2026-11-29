import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import socket
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx2
import pytest

from backend.app import analysis


KEY = "synthetic_groq_transport_key"
BUDGET = analysis.Budget(KEY, "wire-test", 1, 8000, datetime.now(timezone.utc) + timedelta(hours=1))


@pytest.fixture
def offline_transport(monkeypatch):
    def execute(handler, payload, prompt=None):
        async def run():
            def blocked(*_args, **_kwargs):
                raise AssertionError("Offline check attempted network access")

            with monkeypatch.context() as isolated:
                isolated.setattr(socket, "getaddrinfo", blocked)
                isolated.setattr(socket.socket, "connect", blocked)
                isolated.setattr(socket.socket, "connect_ex", blocked)
                isolated.setattr(httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(handler))
                return await analysis._groq_request(
                    payload, prompt if prompt is not None else analysis.PROMPT_PATH.read_bytes().decode(), BUDGET,
                )

        return asyncio.run(run())

    return execute


def completion(content="{}", *, refusal=None, finish="stop", role="assistant"):
    return {"finish_reason": finish, "message": {"role": role, "content": content, "refusal": refusal}}


@pytest.mark.parametrize("envelope", [
    {"choices": []},
    {"choices": [completion(), completion()]},
    {"choices": [completion(refusal="synthetic refusal")]},
    {"choices": [completion(refusal={})]},
    {"choices": [completion(finish="length")]},
    {"choices": [completion(role="user")]},
    {"choices": [completion(content={})]},
    {"choices": [{"finish_reason": "stop", "message": []}]},
    {"choices": {"0": completion()}},
    {"choices": [completion()], "model": "other-model"},
])
def test_unusable_provider_envelope_is_rejected(offline_transport, envelope):
    with pytest.raises(analysis.InvalidAnalysis):
        offline_transport(lambda _: httpx2.Response(200, json={"model": analysis.MODEL, **envelope}), {})


def test_duplicate_provider_envelope_field_is_rejected(offline_transport):
    response = json.dumps({"model": analysis.MODEL, "choices": [completion()]})
    body = '{"model":"other-model",' + response[1:]
    with pytest.raises(analysis.InvalidAnalysis):
        offline_transport(lambda _: httpx2.Response(200, content=body), {})


def test_product_groq_admission_is_closed_and_bound_to_review(monkeypatch):
    report = "a" * 64
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_CONFIRMED", "1")
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_WINDOW", BUDGET.window)
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_UNTIL", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_RPD", "1")
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_RPM", "4")
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_TPD", "8000")
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    legacy = f"{analysis.MODEL}:{analysis.PROMPT_VERSION}:{analysis.PROMPT_SHA256}"
    monkeypatch.setenv("SHIFTLENS_GROQ_ADMISSION", legacy)
    assert analysis.budget_from_environment() is None

    identifier = analysis.admission_id(report)
    assert identifier.startswith("shiftlens-groq-admission-v2:")
    assert identifier != analysis.admission_id("b" * 64)
    monkeypatch.setenv("SHIFTLENS_GROQ_ADMISSION", identifier)
    assert analysis.budget_from_environment() is None

    monkeypatch.setattr(analysis, "APPROVED_REPORT_SHA256", report)
    assert analysis.budget_from_environment().rpm == 4
    with monkeypatch.context() as unconfirmed:
        unconfirmed.delenv("SHIFTLENS_GROQ_FREE_RPM")
        assert analysis.budget_from_environment() is None
    monkeypatch.setenv("SHIFTLENS_GROQ_ADMISSION", "shiftlens-groq-admission-v1:" + identifier.split(":", 1)[1])
    assert analysis.budget_from_environment() is None
    monkeypatch.setenv("SHIFTLENS_GROQ_ADMISSION", identifier)
    assert analysis.admission_id("0" * 64) != (
        "shiftlens-groq-admission-v2:fc0150e6d7309a21d15ea257330c56c5644405f3ca4c8860d76b8f6f0327d9a8"
    )
    monkeypatch.setattr(analysis, "MAX_OUTPUT_TOKENS", 2048)
    assert analysis.budget_from_environment() is None


def test_prompt_is_the_exact_approved_product_version():
    expected = "06d0098d37cf9ad1560b178eadab7044cda79aa23f7d7f3311dc8180fec5800f"
    assert analysis.PROMPT_VERSION == "groq-product-evidence-v1"
    assert sha256(analysis.PROMPT_PATH.read_bytes()).hexdigest() == expected == analysis.PROMPT_SHA256
    assert analysis.load_prompt().encode("utf-8") == analysis.PROMPT_PATH.read_bytes()


def test_evidence_selection_fingerprint_invalidates_an_old_admission(monkeypatch):
    report = "a" * 64
    previous = analysis.admission_id(report)
    monkeypatch.setattr(analysis, "selection_fingerprint", lambda: "b" * 64, raising=False)
    assert analysis.admission_id(report) != previous


def fixture_projection(index, count):
    kinds = ("CONTROLLER_MESSAGE", "SUPERVISOR_NOTE", "CONTROLLER_MESSAGE", "SUPERVISOR_NOTE")
    return [{"evidence_id": f"private-raw-record-{index}-{pos}", "kind": kinds[pos],
             "text": f"Синтетическое свидетельство «{index}.{pos}»"} for pos in range(count)]


def audit_product_request(request, event, records):
    assert request.method == "POST"
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert dict(request.headers) == {
        "host": "api.groq.com", "authorization": f"Bearer {KEY}",
        "content-type": "application/json", "content-length": str(len(request.content)),
    }
    assert KEY.encode() not in request.content
    assert str(event).encode() not in request.content
    assert b"private-raw-record" not in request.content
    envelope = json.loads(request.content)
    assert set(envelope) == {"model", "messages", "response_format", "max_completion_tokens"}
    assert envelope["model"] == "openai/gpt-oss-20b" and envelope["max_completion_tokens"] == 1536
    system, user = envelope["messages"]
    assert set(system) == set(user) == {"role", "content"}
    assert (system["role"], user["role"]) == ("system", "user")
    assert sha256(system["content"].encode()).hexdigest() == "06d0098d37cf9ad1560b178eadab7044cda79aa23f7d7f3311dc8180fec5800f"
    output = envelope["response_format"]
    assert output["type"] == "json_schema" and output["json_schema"]["strict"] is True
    assert sha256(json.dumps(output, sort_keys=True).encode()).hexdigest() == WIRE_RESPONSE_SHA256
    payload = json.loads(user["content"])
    assert set(payload) == {"event_id", "evidence"} and UUID(payload["event_id"]).version == 5
    assert payload["event_id"] == str(uuid5(NAMESPACE_URL, f"shiftlens:event:{event}"))
    evidence = payload["evidence"]
    assert len(evidence) == len(records)
    assert len({item["evidence_id"] for item in evidence}) == len(records)
    for item, expected in zip(evidence, records, strict=True):
        assert set(item) == {"evidence_id", "source_type", "text"} and UUID(item["evidence_id"]).version == 5
        assert item["evidence_id"] == str(uuid5(NAMESPACE_URL, f"shiftlens:evidence:{event}:{expected['evidence_id']}"))
        assert (item["source_type"], item["text"]) == (expected["kind"], expected["text"])
    return payload


WIRE_RESPONSE_SHA256 = "ff9870355219dcde036f744c84e863df54093817388186b4ab90a044ec0a5bcc"


def test_40_product_requests_are_serialized_and_isolated(offline_transport):
    hashes, events, references = [], set(), set()
    reserves = []
    for index in range(40):
        event = UUID(int=index + 1, version=4)
        records = fixture_projection(index, index % 4 + 1)
        payload, _ = analysis.evidence_payload(event, records)

        def capture(request):
            verified = audit_product_request(request, event, records)
            hashes.append(sha256(request.content).hexdigest())
            reserved = analysis.request_reserve(request)
            assert reserved == len(request.content) + 1536 + 24
            reserves.append(reserved)
            events.add(verified["event_id"])
            references.update(item["evidence_id"] for item in verified["evidence"])
            return httpx2.Response(200, json={"model": analysis.MODEL, "choices": [completion("{}")]})

        assert offline_transport(capture, payload).body == "{}"
    assert (len(hashes), len(set(hashes)), len(events), len(references)) == (40, 40, 40, 100)
    assert len(reserves) == 40 and all(0 < tokens <= 8000 for tokens in reserves)
    print("Product Groq offline capture: 40/40; 40 event aliases; 100 evidence aliases; 0 network calls; "
          f"ordered body hashes SHA-256 {sha256(chr(10).join(hashes).encode()).hexdigest()}")
    print(f"Technical fixtures only: reserve {min(reserves)}–{max(reserves)} per request, {sum(reserves)} total; "
          f"20/20 capacity {sum(reserves[:20])} / {sum(reserves[20:])}.")


@pytest.mark.parametrize("mutation", ["source-id", "gold", "prompt-example", "cross-event", "foreign-uuid"])
def test_wire_audit_rejects_prohibited_data(offline_transport, mutation):
    event = uuid4()
    records = fixture_projection(0, 2)
    payload, _ = analysis.evidence_payload(event, records)
    prompt = None
    if mutation == "source-id":
        payload["event_id"] = str(event)
    if mutation == "gold":
        payload["expected"] = {"status": "NEEDS_REVIEW"}
    if mutation == "prompt-example":
        prompt = analysis.PROMPT_PATH.read_bytes().decode() + "\n" + records[0]["text"]
    if mutation == "cross-event":
        payload["evidence"][0]["text"] = fixture_projection(1, 1)[0]["text"]
    if mutation == "foreign-uuid":
        other, _ = analysis.evidence_payload(uuid4(), records)
        payload["evidence"][0]["evidence_id"] = other["evidence"][0]["evidence_id"]

    captured = []

    def capture(request):
        captured.append(request)
        return httpx2.Response(200, json={"model": analysis.MODEL, "choices": [completion()]})

    offline_transport(capture, payload, prompt)
    assert len(captured) == 1
    with pytest.raises(AssertionError):
        audit_product_request(captured[0], event, records)
