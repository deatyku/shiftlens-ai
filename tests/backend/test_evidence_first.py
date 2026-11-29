import json
from uuid import UUID

import httpx2
import pytest

from backend.app import analysis, groq_demo


def test_evidence_first_wire_contract_and_abstention():
    payload, _ = analysis.evidence_payload(UUID(int=1), [
        {"evidence_id": "a", "kind": "CONTROLLER_MESSAGE", "text": "Состояние изменилось."},
    ])
    source = payload["evidence"][0]["evidence_id"]
    schema = analysis.request_body(payload, analysis.load_prompt(demo=True), demo=True)
    properties = schema["response_format"]["json_schema"]["schema"]["properties"]
    assert set(properties) == {"suggested_category", "status", "evidence_ids", "requires_review"}
    reply = dict(suggested_category=None, status="NEEDS_REVIEW", evidence_ids=[source], requires_review=True)

    def validate(value):
        return analysis.validate_reply(analysis.ProviderReply(json.dumps(value), analysis.MODEL),
                                       payload, "offline-placeholder", demo=True)

    assert validate(reply).suggested_category is None
    for change in ({"explanation": "Неподтверждённый текст"}, {"evidence_ids": ["unknown"]},
                   {"evidence_ids": [source, source]}, {"suggested_category": "OTHER"},
                   {"requires_review": False}):
        with pytest.raises(analysis.InvalidAnalysis):
            validate({**reply, **change})


def test_provider_observation_preserves_model_json_and_usage(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIFTLENS_GROQ_DEMO_PROVIDER_DIR", str(tmp_path))
    alias = str(UUID(int=1))
    content = '{ "status": "NEEDS_REVIEW" }'
    usage = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}
    response = httpx2.Response(200, headers={"x-ratelimit-remaining-tokens": "7980", "x-request-id": "req_offline"},
                              json={"id": "response-offline", "model": analysis.MODEL, "usage": usage,
                                    "choices": [{"finish_reason": "stop", "message": {"content": content}}]})
    groq_demo.record_acceptance_response(alias, response, "offline-test-provider-key")
    saved = json.loads((tmp_path / f"{alias}.json").read_bytes())
    assert saved["content"] == content and saved["usage"] == usage and saved["http_status"] == 200
    assert saved["headers"] == {"x-ratelimit-remaining-tokens": "7980", "x-request-id": "req_offline"}
    with pytest.raises(FileExistsError):
        groq_demo.record_acceptance_response(alias, response, "offline-test-provider-key")
