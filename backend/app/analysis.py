"""Validate and store one Groq proposal, independently from master decisions."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx2
import pydantic
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.app import groq_demo
from backend.app.groq_access import cloud_allowed, selection_fingerprint
from backend.app.groq_approval import APPROVED_REPORT_SHA256
from backend.app.groq_quota import (
    QUOTA_LOCK, AnalysisBusy, AnalysisQuotaExceeded, dispatch, finish, inspect, parse_confirmed_rpm, recover, reserve,
)
from backend.app.persistence import read_stop
from backend.app.stop_evidence import attach_demo_citations


MODEL = "openai/gpt-oss-20b"
PROMPT_VERSION = "groq-product-evidence-v1"
DEMO_PROMPT_VERSION = groq_demo.PROMPT_VERSION
PROMPT_PATH = Path(__file__).resolve().parents[2] / f"docs/ai/prompts/{PROMPT_VERSION}.txt"
PROMPT_SHA256 = "06d0098d37cf9ad1560b178eadab7044cda79aa23f7d7f3311dc8180fec5800f"
DEMO_PROMPT_PATH = PROMPT_PATH.with_name(f"{DEMO_PROMPT_VERSION}.txt")
DEMO_PROMPT_SHA256 = "1e4c9ef1cc0773bb2703d7d419f4a1919d76db0e2f5aca0e9536ce2194b11133"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
MAX_OUTPUT_TOKENS = 1536
TIMEOUT = 15
PURPOSE = "stop-classification"


class InvalidAnalysis(ValueError):
    pass


class ProviderFailure(Exception):
    def __init__(self, code: str):
        self.code = code


class EvidenceProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    suggested_category: Literal["BREAKDOWN", "CHANGEOVER", "MATERIAL_WAIT", "OTHER"] | None
    status: Literal["SUGGESTED", "NEEDS_REVIEW"]
    evidence_ids: list[str]
    requires_review: bool


class Proposal(EvidenceProposal):
    event_id: str
    explanation: str = Field(min_length=1, max_length=1000)


@dataclass(frozen=True)
class Budget:
    key: str = field(repr=False)
    window: str
    requests: int
    tokens: int
    until: datetime
    tpm: int = 8000
    rpm: int | None = None
    demo: bool = False


@dataclass(frozen=True)
class ProviderReply:
    body: str
    model: str


def budget_from_environment():
    if (APPROVED_REPORT_SHA256 is None or os.getenv("SHIFTLENS_GROQ_FREE_CONFIRMED") != "1"
            or os.getenv("SHIFTLENS_GROQ_ADMISSION") != admission_id(APPROVED_REPORT_SHA256)):
        return None
    key = os.getenv("GROQ_API_KEY", "")
    window = os.getenv("SHIFTLENS_GROQ_FREE_WINDOW", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", window):
        return None
    try:
        requests = int(os.getenv("SHIFTLENS_GROQ_FREE_RPD", ""))
        tokens = int(os.getenv("SHIFTLENS_GROQ_FREE_TPD", ""))
        tpm = int(os.getenv("SHIFTLENS_GROQ_FREE_TPM", "8000"))
        rpm = parse_confirmed_rpm(os.getenv("SHIFTLENS_GROQ_FREE_RPM", ""))
        until = datetime.fromisoformat(os.getenv("SHIFTLENS_GROQ_FREE_UNTIL", ""))
    except ValueError:
        return None
    now = datetime.now(timezone.utc)
    if until.tzinfo is None or not now < until <= now + timedelta(days=1):
        return None
    if not 1 <= requests <= 1000 or not 1 <= tokens <= 200_000 or not 1 <= tpm <= 8000:
        return None
    return Budget(key, window, requests, tokens, until, tpm, rpm)


def load_prompt(*, demo=False) -> str | None:
    path, expected = (DEMO_PROMPT_PATH, DEMO_PROMPT_SHA256) if demo else (PROMPT_PATH, PROMPT_SHA256)
    try:
        source = path.read_bytes()
        if sha256(source).hexdigest() == expected:
            return source.decode("utf-8")
    except (OSError, UnicodeError):
        pass
    return None


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidAnalysis("Duplicate response key")
        result[key] = value
    return result


def validate_result(body: str, event_id, source_types: dict[str, str], *, demo=False) -> EvidenceProposal:
    try:
        schema = EvidenceProposal if demo else Proposal
        candidate = schema.model_validate(json.loads(body, object_pairs_hook=unique_fields))
    except (TypeError, ValueError) as exc:
        raise InvalidAnalysis("Response does not match the analysis schema") from exc
    if isinstance(candidate, Proposal) and (
        candidate.event_id != str(event_id) or not candidate.explanation.strip() or "\x00" in candidate.explanation
    ):
        raise InvalidAnalysis("Invalid response event or explanation")
    cited = set(candidate.evidence_ids)
    if (not cited or len(cited) != len(candidate.evidence_ids) or not cited <= source_types.keys()
            or (not demo and {source_types[item] for item in cited} != set(source_types.values()))):
        raise InvalidAnalysis("Incorrect evidence set")
    review = candidate.status == "NEEDS_REVIEW"
    if review != candidate.requires_review or review != (candidate.suggested_category is None):
        raise InvalidAnalysis("Status and category disagree")
    return candidate


def request_body(payload, prompt, *, demo=False):
    schema = (EvidenceProposal if demo else Proposal).model_json_schema()
    if not demo:
        # Retain the product wire field order and serialized reserve.
        fields = ("event_id", "suggested_category", "status", "explanation", "evidence_ids", "requires_review")
        schema["properties"] = {name: schema["properties"][name] for name in fields}
        schema["required"] = list(fields)
    schema.pop("title")
    for definition in schema["properties"].values():
        for keyword in ("title", "minLength", "maxLength"):
            definition.pop(keyword, None)
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
        ],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "stop_analysis", "strict": True, "schema": schema,
        }},
        "max_completion_tokens": MAX_OUTPUT_TOKENS,
    }


def contract_manifest() -> dict:
    return {
        "product_contract": "event-evidence-list-v1",
        "provider": "groq",
        "purpose": PURPOSE,
        "endpoint": GROQ_URL,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": PROMPT_SHA256,
        "wire_configuration": request_body({}, ""),
        "timeout_seconds": TIMEOUT,
        "httpx2": httpx2.__version__,
        "pydantic": pydantic.__version__,
        "evidence_selection": selection_fingerprint(),
        "adapter_code_sha256": sha256(Path(__file__).read_text(encoding="utf-8").encode()).hexdigest(),
        "quota_code_sha256": sha256(Path(__file__).with_name("groq_quota.py").read_text(encoding="utf-8").encode()).hexdigest(),
    }


def admission_id(report_sha256: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", report_sha256):
        raise ValueError("Expected an approved report SHA-256")
    manifest = {**contract_manifest(), "report_sha256": report_sha256}
    fingerprint = sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return f"shiftlens-groq-admission-v2:{fingerprint}"


def evidence_payload(event, evidence):
    event_alias = uuid5(NAMESPACE_URL, f"shiftlens:event:{event}")
    opaque = {
        str(uuid5(NAMESPACE_URL, f"shiftlens:evidence:{event}:{item['evidence_id']}")): item["evidence_id"]
        for item in evidence
    }
    to_opaque = {source_id: alias for alias, source_id in opaque.items()}
    return {"event_id": str(event_alias), "evidence": [
        {"evidence_id": to_opaque[item["evidence_id"]], "source_type": item["kind"], "text": item["text"]}
        for item in evidence
    ]}, opaque


def groq_request(payload, prompt, key, *, demo=False):
    return httpx2.Request("POST", GROQ_URL, headers={"Authorization": f"Bearer {key}"},
                          json=request_body(payload, prompt, demo=demo))


def request_reserve(request) -> int:
    return len(request.content) + MAX_OUTPUT_TOKENS + 24


def validate_reply(reply, payload, key, *, demo=False):
    if reply.model != MODEL or key in reply.body or key in reply.model:
        raise InvalidAnalysis("Unsafe provider response")
    proposal = validate_result(reply.body, payload["event_id"], {
        item["evidence_id"]: item["source_type"] for item in payload["evidence"]
    }, demo=demo)
    if isinstance(proposal, Proposal) and key in proposal.explanation:
        raise InvalidAnalysis("Unsafe provider response")
    return proposal


async def _groq_request(payload, prompt, budget):
    request = groq_request(payload, prompt, budget.key, demo=budget.demo)
    try:
        async with asyncio.timeout(TIMEOUT):
            async with httpx2.AsyncClient(
                transport=httpx2.AsyncHTTPTransport(retries=0),
                follow_redirects=False, trust_env=False, timeout=TIMEOUT,
            ) as client:
                response = await client.send(request)
                if budget.demo:
                    try:
                        groq_demo.record_acceptance_response(payload["event_id"], response, budget.key)
                    except (ValueError, OSError):
                        if response.is_success:
                            raise InvalidAnalysis("Provider observation could not be preserved") from None
                response.raise_for_status()
                try:
                    result = json.loads(response.content, object_pairs_hook=unique_fields)
                except (ValueError, TypeError) as exc:
                    raise InvalidAnalysis("Invalid provider envelope") from exc
                if not isinstance(result, dict) or result.get("model") != MODEL:
                    raise InvalidAnalysis("Invalid provider model")
                choices = result.get("choices")
                if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                    raise InvalidAnalysis("Expected one provider choice")
                choice = choices[0]
                message = choice.get("message")
                if (choice.get("finish_reason") != "stop" or not isinstance(message, dict)
                        or message.get("role") != "assistant" or message.get("refusal") is not None
                        or not isinstance(message.get("content"), str)):
                    raise InvalidAnalysis("Incomplete provider response")
                return ProviderReply(message["content"], result["model"])
    except httpx2.HTTPStatusError as exc:
        safe = "PROVIDER_RATE_LIMIT" if exc.response.status_code == 429 else "PROVIDER_HTTP_ERROR"
        raise ProviderFailure(safe) from None
    except (TimeoutError, httpx2.TimeoutException):
        raise ProviderFailure("PROVIDER_TIMEOUT") from None
    except httpx2.HTTPError:
        raise ProviderFailure("PROVIDER_TRANSPORT_ERROR") from None


def _row(connection, sql, **parameters):
    return connection.execute(text(sql), parameters).mappings().first()


def _saved(connection, analysis_id):
    row = dict(_row(connection, """
        SELECT id,event_id,requested_provider,actual_provider,model,analyzed_at,prompt_version,
            result_origin,status,suggested_category,explanation,error_code
        FROM ai_analyses WHERE id=:id
    """, id=analysis_id))
    links = connection.execute(text("""
        SELECT record_id,use_kind FROM ai_evidence WHERE analysis_id=:id ORDER BY record_id
    """), {"id": analysis_id}).mappings().all()
    row["analysis_id"] = str(row.pop("id"))
    row["event_id"] = str(row["event_id"])
    row["analyzed_at"] = row["analyzed_at"].astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    row["input_evidence_ids"] = [link["record_id"] for link in links if link["use_kind"] == "INPUT"]
    row["evidence_ids"] = [link["record_id"] for link in links if link["use_kind"] == "CITED"]
    row["requires_review"] = row["status"] != "SUGGESTED"
    attach_demo_citations(connection, row)
    return row


def _complete(connection, request_id, event_id, actor_id, *, status, error=None, explanation=None,
              model=None, category=None, actual_provider=None, inputs=(), cites=(), quota_blocked=False,
              demo=False):
    analysis_id = uuid4()
    connection.execute(text("""
        INSERT INTO ai_analyses (id,event_id,actor_id,requested_provider,actual_provider,model,analyzed_at,
            prompt_version,result_origin,status,suggested_category,explanation,error_code)
        VALUES (:id,:event,:actor,'groq',:actual,:model,clock_timestamp(),:prompt,:origin,:status,
            :category,:explanation,:error)
    """), {
        "id": analysis_id, "event": event_id, "actor": actor_id, "actual": actual_provider, "model": model,
        "prompt": DEMO_PROMPT_VERSION if demo else PROMPT_VERSION,
        "origin": "MODEL" if model else "SYSTEM", "status": status,
        "category": category, "explanation": explanation, "error": error,
    })
    links = [{"id": analysis_id, "event": event_id, "record": item, "kind": kind}
             for values, kind in ((inputs, "INPUT"), (cites, "CITED")) for item in values]
    if links:
        connection.execute(text("""
            INSERT INTO ai_evidence (analysis_id,event_id,record_id,use_kind)
            VALUES (:id,:event,:record,:kind)
        """), links)
    connection.execute(text("""
        UPDATE analysis_requests SET analysis_id=:analysis, quota_blocked=:blocked WHERE id=:id
    """), {"id": request_id, "analysis": analysis_id, "blocked": quota_blocked})
    return _saved(connection, analysis_id)


def _demo_access(connection, event, record, actor, product_fingerprint):
    permit = groq_demo.authorize(connection, product_fingerprint, MODEL)
    if permit is None or record not in permit.permit.events:
        raise groq_demo.DemoNotAllowed
    if not groq_demo.stage_allows(permit, record):
        raise groq_demo.DemoNotAllowed
    bundle, _ = groq_demo.EVENTS[record]
    if not cloud_allowed(connection, event, actor, "groq", MODEL, groq_demo.PURPOSE, required_bundle=bundle):
        raise groq_demo.DemoNotAllowed
    return permit


def analyze(engine, event_id, actor, idempotency_key: UUID | None = None, *, provider=None, demo=False):
    if actor is None or "MASTER" not in actor["roles"]:
        return None
    # Do not grant a dual-role actor permission to send unpublished inputs to a provider.
    stop = read_stop(engine, event_id, {"id": actor["id"], "roles": ["MASTER"]})
    if stop is None:
        return None
    event = UUID(str(event_id))
    actor_id = actor["id"]
    payload, opaque = evidence_payload(event, stop["evidence"])
    source_ids = set(opaque.values())
    request_id = uuid4()
    idempotency = uuid4() if demo else idempotency_key or uuid4()
    if demo:
        key = os.getenv("GROQ_API_KEY", "")
        if (APPROVED_REPORT_SHA256 is not None or not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key)
                or engine.url.host not in {"127.0.0.1", "localhost", "::1"}
                or engine.url.database != "shiftlens_eval"):
            raise groq_demo.DemoNotAllowed
        product_fingerprint = admission_id("0" * 64)
    recover(engine)
    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": QUOTA_LOCK})
        if demo:
            permit = _demo_access(connection, event, stop["state_record_id"], actor, product_fingerprint)
            budget = Budget(key, permit.window, len(permit.permit.events),
                            sum(groq_demo.EVENTS[record][1] for record in permit.permit.events),
                            permit.until, rpm=1, demo=True)
            existing = _row(connection, """
                SELECT r.id,r.analysis_id FROM analysis_requests r
                JOIN groq_quota_attempts q ON q.id=r.id
                WHERE r.event_id=:event AND q.quota_window=:window
            """, event=event, window=permit.window)
        else:
            budget = budget_from_environment() if source_ids else None
            existing = _row(connection, """
                SELECT id,analysis_id FROM analysis_requests
                WHERE event_id=:event AND actor_id=:actor AND idempotency_key=:key
            """, event=event, actor=actor_id, key=idempotency)
        if existing is not None:
            if existing["analysis_id"] is not None:
                saved = _saved(connection, existing["analysis_id"])
                return {**saved, "reused": True} if demo else saved
            attempt = inspect(connection, existing["id"])
            if attempt is not None and attempt["state"] in {"RESERVED", "DISPATCHING"}:
                raise AnalysisBusy
            sent = attempt is not None and attempt["dispatched_at"] is not None
            return _complete(connection, existing["id"], event, actor_id, status="PROVIDER_UNAVAILABLE",
                             error="ANALYSIS_INTERRUPTED", inputs=source_ids if sent else (),
                             quota_blocked=attempt is not None and attempt["state"] == "UNKNOWN", demo=demo)

        prompt, reserved = None, 0
        error = "PROVIDER_DISABLED"
        if budget is not None and source_ids:
            if not demo and not cloud_allowed(connection, event, actor, "groq", MODEL, PURPOSE):
                error = "CLOUD_TRANSFER_NOT_ALLOWED"
            else:
                prompt = load_prompt(demo=True) if demo else load_prompt()
                error = "PROMPT_INTEGRITY_FAILURE"
                if prompt is not None:
                    reserved = request_reserve(groq_request(payload, prompt, budget.key, demo=True)
                                               if demo else groq_request(payload, prompt, budget.key))
                    if demo and reserved != groq_demo.EVENTS[stop["state_record_id"]][1]:
                        raise groq_demo.DemoNotAllowed
                    reserve(connection, request_id, budget, reserved)

        connection.execute(text("""
            INSERT INTO analysis_requests (id,actor_id,event_id,idempotency_key,quota_window,reserved_tokens)
            VALUES (:id,:actor,:event,:key,:window,:tokens)
        """), {"id": request_id, "actor": actor_id, "event": event, "key": idempotency,
                "window": budget.window if reserved else None, "tokens": reserved})
        if not source_ids:
            return _complete(connection, request_id, event, actor_id, status="NEEDS_REVIEW",
                             explanation="Добавьте свидетельства об остановке и уточните её причину.", demo=demo)
        if not reserved:
            return _complete(connection, request_id, event, actor_id, status="PROVIDER_UNAVAILABLE",
                             error=error, demo=demo)

    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": QUOTA_LOCK})
        expired = budget.until <= datetime.now(timezone.utc)
        if demo:
            try:
                current = _demo_access(connection, event, stop["state_record_id"], actor, product_fingerprint)
                allowed = current == permit
            except groq_demo.DemoNotAllowed:
                allowed = False
        else:
            allowed = not expired and cloud_allowed(connection, event, actor, "groq", MODEL, PURPOSE)
        if expired or not allowed:
            finish(connection, request_id, reason="NOT_SENT")
            return _complete(connection, request_id, event, actor_id, status="PROVIDER_UNAVAILABLE",
                             error="FREE_WINDOW_EXPIRED" if expired else "CLOUD_TRANSFER_NOT_ALLOWED", demo=demo)
        dispatch(connection, request_id, budget)

    unknown = blocked = False
    reason = None
    try:
        reply = provider(payload, prompt, budget) if provider else asyncio.run(_groq_request(payload, prompt, budget))
        proposal = validate_reply(reply, payload, budget.key, demo=demo)
        outcome = {"status": proposal.status, "category": proposal.suggested_category,
                   # The existing product table requires a non-null value for successful rows.
                   "explanation": "" if demo else proposal.explanation.strip(), "model": reply.model,
                   "actual_provider": "groq", "inputs": source_ids,
                   "cites": [opaque[item] for item in proposal.evidence_ids]}
    except ProviderFailure as exc:
        reason = exc.code
        unknown = reason in {"PROVIDER_TIMEOUT", "PROVIDER_TRANSPORT_ERROR"}
        blocked = reason == "PROVIDER_RATE_LIMIT"
        outcome = {"status": "PROVIDER_UNAVAILABLE", "error": exc.code, "inputs": source_ids,
                   "actual_provider": "groq", "quota_blocked": unknown or blocked}
    except InvalidAnalysis:
        reason = "INVALID_MODEL_RESPONSE"
        outcome = {"status": "INVALID_RESPONSE", "error": "INVALID_MODEL_RESPONSE", "inputs": source_ids,
                   "actual_provider": "groq"}
    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": QUOTA_LOCK})
        existing = _row(connection, "SELECT analysis_id FROM analysis_requests WHERE id=:id", id=request_id)
        if existing["analysis_id"] is not None:
            return _saved(connection, existing["analysis_id"])
        attempt = inspect(connection, request_id)
        if attempt["state"] == "UNKNOWN":
            outcome = {"status": "PROVIDER_UNAVAILABLE", "error": "ANALYSIS_INTERRUPTED",
                       "inputs": source_ids, "actual_provider": "groq", "quota_blocked": True}
        else:
            if demo and reason is None:
                reason = f"DEMO:{permit.permit.contract_sha256}:{permit.permit_sha256}"
            finish(connection, request_id, unknown=unknown, blocked=blocked, reason=reason)
        return _complete(connection, request_id, event, actor_id, demo=demo, **outcome)
