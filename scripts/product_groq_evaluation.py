"""Local, separately authorized evaluation of the frozen product Groq contract."""

from argparse import ArgumentParser
import asyncio
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
from typing import Literal
from unittest.mock import patch
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.app import analysis


TOTAL = 40
EVALUATION_VERSION = "product-groq-evaluation-v1"
RPM, TPM, RPD, TPD = 30, 8_000, 1_000, 200_000
MOCK_KEY = "synthetic_product_evaluation_only"
STATE_ROOT = Path(__file__).resolve().parents[1] / "reports" / "product-groq-evaluation"
Category = Literal["BREAKDOWN", "CHANGEOVER", "MATERIAL_WAIT", "OTHER"]


class EvaluationError(ValueError):
    """A safe operator error with no case text, credentials or answers."""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Evidence(StrictModel):
    source_id: str = Field(pattern=r"^src-[a-z0-9]{2,48}$")
    source_type: Literal["CONTROLLER_MESSAGE", "SUPERVISOR_NOTE"]
    text: str = Field(min_length=1)


class Input(StrictModel):
    case_id: str = Field(pattern=r"^case-[a-z0-9]{2,48}$")
    evidence: list[Evidence] = Field(min_length=1)


class Gold(StrictModel):
    case_id: str
    stratum: Literal["CLEAR", "CONFLICT", "INSUFFICIENT"]
    category: Category | None
    status: Literal["SUGGESTED", "NEEDS_REVIEW"]
    required_facts: list[str] = Field(min_length=1)
    reference_options: list[list[str]] = Field(min_length=1)
    clarification_criterion: str | None


class Review(StrictModel):
    case_id: str
    reviewer: str = Field(pattern=r"^[A-Za-z0-9_-]{2,80}$")
    grounded: bool
    no_invention: bool
    clarification_ok: bool


class ScoringCost(StrictModel):
    amount_kzt: str = Field(pattern=r"^0(?:\.0+)?$")
    confirmed: bool
    operator: str = Field(min_length=1, max_length=80)
    reference: str = Field(min_length=1, max_length=200)


@dataclass(frozen=True)
class Study:
    inputs: tuple[Input, ...]
    fingerprint: str
    manifest: dict
    prompt: str


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def canonical(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def strict_json(raw: bytes):
    def reject(_value):
        raise EvaluationError("Nonstandard JSON constant")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=analysis.unique_fields, parse_constant=reject)


def rows(raw: bytes, schema):
    if len(raw) > 2 * 1024 * 1024:
        raise EvaluationError("Evaluation file exceeds 2 MiB")
    try:
        return tuple(schema.model_validate(strict_json(line)) for line in raw.splitlines())
    except (ValueError, TypeError, ValidationError):
        raise EvaluationError(f"Invalid {schema.__name__} JSONL") from None


def read_inputs(raw, prompt):
    cases = rows(raw, Input)
    expected_sizes = Counter({1: 12, 2: 14, 3: 14})
    if len(cases) != TOTAL or Counter(min(len(case.evidence), 3) for case in cases) != expected_sizes:
        raise EvaluationError("Expected 40 inputs with the approved 12/14/14 evidence-size distribution")
    case_ids = {case.case_id for case in cases}
    records = [item for case in cases for item in case.evidence]
    raw_ids = case_ids | {item.source_id for item in records}
    if len(case_ids) != TOTAL or len(raw_ids) != TOTAL + len(records):
        raise EvaluationError("Input identifiers must be unique")
    single_types = {case.evidence[0].source_type for case in cases if len(case.evidence) == 1}
    mixed_types = any(len(case.evidence) >= 3 and len({e.source_type for e in case.evidence}) == 2 for case in cases)
    repeated_type = any(1 < len(case.evidence) and len({e.source_type for e in case.evidence}) == 1 for case in cases)
    if len(single_types) != 2 or not mixed_types or not repeated_type:
        raise EvaluationError("Corpus must cover singleton types, same-type records and mixed sets of at least three")
    input_texts = [record.text.strip() for record in records]
    reserved_id = re.compile(r"(?:case|src)-[a-z0-9]{2,48}", re.IGNORECASE)
    reserved_label = re.compile(r"\b(?:BREAKDOWN|CHANGEOVER|MATERIAL_WAIT|OTHER|NEEDS_REVIEW|SUGGESTED|INSUFFICIENT|CONFLICT|CLEAR)\b")
    if reserved_id.search(prompt) or any(
        not text or "\x00" in text or text in prompt or reserved_id.search(text) or reserved_label.search(text)
        for text in input_texts
    ):
        raise EvaluationError("Evidence text or instruction contains a forbidden identifier, overlap or control character")
    return cases


def read_gold(raw, cases):
    values = rows(raw, Gold)
    by_id = {item.case_id: item for item in values}
    if len(values) != TOTAL or len(by_id) != TOTAL or by_id.keys() != {case.case_id for case in cases}:
        raise EvaluationError("Gold must contain exactly one independent row per input")
    distribution = Counter()
    categories = Counter()
    for case in cases:
        item = by_id[case.case_id]
        distribution[item.stratum, min(len(case.evidence), 3)] += 1
        known = {row.source_id: row.source_type for row in case.evidence}
        if item.stratum == "CLEAR":
            if item.category is None or item.status != "SUGGESTED" or item.clarification_criterion is not None:
                raise EvaluationError("Unexpected clear-case gold contract")
            categories[item.category] += 1
        elif (item.category is not None or item.status != "NEEDS_REVIEW"
              or not (item.clarification_criterion or "").strip()):
            raise EvaluationError("Unexpected review-case gold contract")
        if not all(fact.strip() for fact in item.required_facts):
            raise EvaluationError("Blank required fact")
        for option in item.reference_options:
            references = set(option)
            if (len(references) != len(option) or not references <= known.keys()
                    or {known[ref] for ref in references} != set(known.values())):
                raise EvaluationError("Gold references must cover existing source types without duplicates")
    if distribution != Counter({("CLEAR", 1): 8, ("CLEAR", 2): 8, ("CLEAR", 3): 8,
                                 ("CONFLICT", 2): 4, ("CONFLICT", 3): 4,
                                 ("INSUFFICIENT", 1): 4, ("INSUFFICIENT", 2): 2, ("INSUFFICIENT", 3): 2}):
        raise EvaluationError("Unexpected frozen stratum/evidence-size distribution")
    if len(categories) != 4 or set(categories.values()) != {6}:
        raise EvaluationError("Expected six clear cases of each category")
    return by_id


def prompt_or_error():
    prompt = analysis.load_prompt()
    if prompt is None:
        raise EvaluationError("Unverified product instruction")
    return prompt


def configuration():
    return {"version": EVALUATION_VERSION, "model": analysis.MODEL, "endpoint": analysis.GROQ_URL,
            "prompt_version": analysis.PROMPT_VERSION, "prompt_sha256": analysis.PROMPT_SHA256,
            "contract_fingerprint": analysis.admission_id("0" * 64),
            "runner_sha256": digest(Path(__file__).read_text(encoding="utf-8").encode("utf-8"))}


def freeze(inputs: Path, gold: Path, manifest: Path):
    input_bytes, gold_bytes = inputs.read_bytes(), gold.read_bytes()
    cases = read_inputs(input_bytes, prompt_or_error())
    read_gold(gold_bytes, cases)
    document = {**configuration(), "input_sha256": digest(input_bytes), "gold_sha256": digest(gold_bytes)}
    with manifest.open("xb") as target:
        target.write(canonical(document))
    return digest(manifest.read_bytes())


def load_study(inputs: Path, manifest: Path, pin: str) -> Study:
    payload = manifest.read_bytes()
    if digest(payload) != pin:
        raise EvaluationError("Frozen manifest hash differs from the communicated pin")
    document = strict_json(payload)
    config = configuration()
    raw = inputs.read_bytes()
    if (not isinstance(document, dict) or set(document) != {*config, "input_sha256", "gold_sha256"}
            or any(document[key] != value for key, value in config.items())
            or not isinstance(document["gold_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", document["gold_sha256"])
            or document["input_sha256"] != digest(raw)):
        raise EvaluationError("Frozen input hash or product configuration differs")
    prompt = prompt_or_error()
    return Study(read_inputs(raw, prompt), pin, document, prompt)


def case_request(study, case):
    event = uuid5(NAMESPACE_URL, f"shiftlens:evaluation:{study.fingerprint}:{case.case_id}")
    payload, mapping = analysis.evidence_payload(event, [
        {"evidence_id": item.source_id, "kind": item.source_type, "text": item.text} for item in case.evidence
    ])
    return event, payload, mapping


def audit_wire(request, case, payload, study):
    body = strict_json(request.content)
    expected = analysis.request_body(payload, study.prompt)
    fields = {"model", "messages", "response_format", "max_completion_tokens"}
    if (request.method != "POST" or str(request.url) != analysis.GROQ_URL or set(body) != fields
            or dict(request.headers) != {"host": request.url.host, "authorization": f"Bearer {MOCK_KEY}",
                                          "content-type": "application/json", "content-length": str(len(request.content))}
            or body != expected):
        raise EvaluationError("Serialized transport is outside the frozen contract")
    system, user = body["messages"]
    projection = strict_json(user["content"].encode("utf-8"))
    if (system != {"role": "system", "content": study.prompt} or user["role"] != "user"
            or set(projection) != {"event_id", "evidence"} or projection != payload
            or UUID(projection["event_id"]).version != 5):
        raise EvaluationError("Serialized prompt or event projection differs")
    for sent, original in zip(projection["evidence"], case.evidence, strict=True):
        if (set(sent) != {"evidence_id", "source_type", "text"} or UUID(sent["evidence_id"]).version != 5
                or sent["text"] != original.text or sent["source_type"] != original.source_type):
            raise EvaluationError("Serialized evidence is outside the current case")
    if re.search(rb"(?:case|src)-[a-z0-9]{2,48}", request.content, re.IGNORECASE):
        raise EvaluationError("A source identifier occurs in serialized bytes")


def preflight(study, tpm, tpd):
    if not 1 <= tpm <= TPM or not 1 <= tpd <= TPD:
        raise EvaluationError("TPM/TPD exceed the recorded Free ceilings")
    hashes, reserve = [], []

    def blocked(*_args, **_kwargs):
        raise EvaluationError("Network is blocked during preflight")

    async def capture():
        budget = analysis.Budget(MOCK_KEY, "offline", RPD, TPD, datetime.now(timezone.utc) + timedelta(hours=1))
        with (patch.object(socket, "getaddrinfo", blocked), patch.object(socket.socket, "connect", blocked),
              patch.object(socket.socket, "connect_ex", blocked)):
            for case in study.inputs:
                _, payload, _ = case_request(study, case)

                def transport(request):
                    audit_wire(request, case, payload, study)
                    hashes.append(digest(request.content))
                    reserve.append(analysis.request_reserve(request))
                    mechanical = {"event_id": payload["event_id"], "status": "NEEDS_REVIEW",
                                  "suggested_category": None, "requires_review": True,
                                  "explanation": "Техническая заглушка проверки схемы.",
                                  "evidence_ids": [item["evidence_id"] for item in payload["evidence"]]}
                    return httpx2.Response(200, json={"model": analysis.MODEL, "choices": [{"finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(mechanical)}}]})

                with patch.object(httpx2, "AsyncHTTPTransport", lambda **_: httpx2.MockTransport(transport)):
                    reply = await analysis._groq_request(payload, study.prompt, budget)
                analysis.validate_reply(reply, payload, MOCK_KEY)

    asyncio.run(capture())
    if len(hashes) != TOTAL or len(set(hashes)) != TOTAL:
        raise EvaluationError("Offline capture did not contain 40 distinct requests")
    if any(tokens > tpm for tokens in reserve):
        raise EvaluationError("Individual reserve exceeds confirmed TPM")
    if any(tokens > tpd for tokens in reserve):
        raise EvaluationError("Individual reserve exceeds confirmed TPD")
    window_sizes, reservation_by_window = [0], [0]
    for tokens in reserve:
        if reservation_by_window[-1] + tokens > tpd or window_sizes[-1] == RPD:
            window_sizes.append(0)
            reservation_by_window.append(0)
        window_sizes[-1] += 1
        reservation_by_window[-1] += tokens
    return {"captured": TOTAL, "manifest_sha256": study.fingerprint, "wire_sha256": hashes,
            "reserves": reserve, "total_reserved": sum(reserve), "tpm": tpm, "tpd": tpd,
            "window_sizes": window_sizes, "reservation_by_window": reservation_by_window,
            "network_calls": 0}


def live_configuration(pin: str, authorized: bool):
    from backend.app.groq_quota import parse_confirmed_rpm

    if not authorized or os.environ.get("SHIFTLENS_EVAL_APPROVED_MANIFEST_SHA256") != pin:
        raise EvaluationError("Live evaluation needs explicit independent authorization for the pinned manifest")
    if not re.fullmatch(r"[0-9a-f]{64}", pin) or analysis.APPROVED_REPORT_SHA256 is not None:
        raise EvaluationError("Evaluation and admitted product cannot run together")
    if os.environ.get("SHIFTLENS_GROQ_FREE_CONFIRMED") != "1":
        raise EvaluationError("Confirm the account's Free allowance and absence of overage first")
    try:
        key = os.environ["GROQ_API_KEY"]
        window = os.environ["SHIFTLENS_GROQ_FREE_WINDOW"]
        until = datetime.fromisoformat(os.environ["SHIFTLENS_GROQ_FREE_UNTIL"])
        requests = int(os.environ["SHIFTLENS_GROQ_FREE_RPD"])
        tokens = int(os.environ["SHIFTLENS_GROQ_FREE_TPD"])
        rpm = parse_confirmed_rpm(os.environ["SHIFTLENS_GROQ_FREE_RPM"])
        now = datetime.now(timezone.utc)
        if (not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", window)
                or until.tzinfo is None or not now < until <= now + timedelta(days=1)
                or not 1 <= requests <= RPD or not 1 <= tokens <= TPD):
            raise EvaluationError("Invalid or expired Free window configuration")
    except (KeyError, ValueError, TypeError):
        raise EvaluationError("Invalid or expired Free window configuration") from None
    return quota_engine(), analysis.Budget(key, window, requests, tokens, until, rpm=rpm)


def quota_engine():
    from backend.app import persistence
    from sqlalchemy.engine import make_url

    url = make_url(os.environ["SHIFTLENS_GROQ_QUOTA_DATABASE_URL"])
    if (url.get_backend_name() != "postgresql" or url.host not in {"127.0.0.1", "localhost", "::1"}
            or url.set(drivername="postgresql+psycopg") != persistence.postgres_url()):
        raise EvaluationError("Use the explicit shared local PostgreSQL quota ledger")
    engine = persistence.engine_from_env()
    if not persistence.schema_ready(engine):
        raise EvaluationError("Shared PostgreSQL is not ready")
    return engine


def save_result(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    data = canonical(row)
    with temporary.open("xb") as target:
        target.write(data)
        target.flush()
        os.fsync(target.fileno())
    temporary.replace(path)
    return digest(data)


def run_cases(study, verified, *, authorized, max_cases):
    from backend.app import groq_quota as quota

    engine, budget = live_configuration(study.fingerprint, authorized)
    if (verified["manifest_sha256"] != study.fingerprint or verified["captured"] != TOTAL
            or not 1 <= verified["tpm"] <= TPM or not 1 <= verified["tpd"] <= TPD or not 1 <= max_cases <= TOTAL):
        raise EvaluationError("Invalid pinned preflight or batch limit")
    budget = replace(budget, tpm=verified["tpm"], tokens=min(budget.tokens, verified["tpd"]))
    directory = STATE_ROOT / study.fingerprint
    sent = 0
    for index, case in enumerate(study.inputs):
        if sent == max_cases:
            break
        request_id, payload, _ = case_request(study, case)
        request = analysis.groq_request(payload, study.prompt, budget.key)
        tokens = analysis.request_reserve(request)
        if tokens != verified["reserves"][index] or digest(request.content) != verified["wire_sha256"][index]:
            raise EvaluationError("Live request differs from offline evidence")
        quota.recover(engine)
        with engine.begin() as connection:
            quota.lock(connection)
            status = quota.inspect(connection, request_id)
            if status is not None:
                if status["state"] in ("UNKNOWN", "COMPLETED"):
                    continue
                raise quota.AnalysisBusy
            quota.reserve(connection, request_id, budget, tokens)
        with engine.begin() as connection:
            quota.dispatch(connection, request_id, budget)
        unknown, blocked = False, False
        result, error = None, None
        try:
            reply = asyncio.run(analysis._groq_request(payload, study.prompt, budget))
            result = analysis.validate_reply(reply, payload, budget.key).model_dump()
        except analysis.InvalidAnalysis:
            error = "INVALID_RESPONSE"
        except analysis.ProviderFailure as exc:
            error = exc.code
            blocked = error == "PROVIDER_RATE_LIMIT"
            unknown = error in {"PROVIDER_TIMEOUT", "PROVIDER_TRANSPORT_ERROR"}
        row = {"request_id": str(request_id), "wire_sha256": verified["wire_sha256"][index],
               "result": result, "error": error}
        with engine.begin() as connection:
            quota.lock(connection)
            row_digest = save_result(directory / f"{request_id}.json", row)
            reason = f"evaluation_result:{row_digest}" if result is not None else error
            quota.finish(connection, request_id, unknown=unknown, blocked=blocked, reason=reason)
        sent += 1
        if unknown or blocked:
            break
    return {"sent_this_run": sent, "denominator": TOTAL}


def reviews(path: Path, cases):
    entries = rows(path.read_bytes(), Review)
    by_id = {row.case_id: row for row in entries}
    identities = {row.reviewer for row in entries}
    if (len(entries) != TOTAL or len(by_id) != TOTAL or by_id.keys() != {case.case_id for case in cases}
            or len(identities) != 1):
        raise EvaluationError("Each independent reviewer must cover all 40 cases")
    return identities.pop(), by_id


def reviewed_rows(study, engine):
    from backend.app import groq_quota as quota

    directory = STATE_ROOT / study.fingerprint
    with engine.connect() as connection:
        for case in study.inputs:
            request_id, payload, mapping = case_request(study, case)
            attempt = quota.inspect(connection, request_id)
            path = directory / f"{request_id}.json"
            state = attempt["state"] if attempt else "UNSENT"
            if state != "COMPLETED" or not path.is_file():
                yield case, mapping, None, state
                continue
            data = path.read_bytes()
            row = strict_json(data)
            wire_sha = digest(analysis.groq_request(payload, study.prompt, MOCK_KEY).content)
            if row.get("request_id") != str(request_id) or row.get("wire_sha256") != wire_sha:
                raise EvaluationError("Private checkpoint is inconsistent with the frozen manifest")
            if not row.get("result"):
                yield case, mapping, None, state
                continue
            if attempt["reason"] != f"evaluation_result:{digest(data)}":
                raise EvaluationError("Private result does not match the committed quota receipt")
            fields = {item["evidence_id"]: item["source_type"] for item in payload["evidence"]}
            result = analysis.validate_result(json.dumps(row["result"]), payload["event_id"], fields)
            yield case, mapping, result, state


def review_packet(study, engine):
    packet = b"".join(canonical({"case_id": case.case_id, "input": case.model_dump(), "attempt_state": state,
                                 "proposal": proposal.model_dump() if proposal else None, "reference_map": mapping})
                      for case, mapping, proposal, state in reviewed_rows(study, engine))
    path = STATE_ROOT / study.fingerprint / f"review-packet-{digest(packet)}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        with path.open("xb") as target:
            target.write(packet)
    elif path.read_bytes() != packet:
        raise EvaluationError("Private reviewer packet was modified")
    return path


def score(study, engine, gold_path, review_a, review_b, cost_path):
    gold_bytes = gold_path.read_bytes()
    if digest(gold_bytes) != study.manifest["gold_sha256"]:
        raise EvaluationError("Frozen gold hash differs")
    gold = read_gold(gold_bytes, study.inputs)
    if review_a.resolve() == review_b.resolve():
        raise EvaluationError("Supply separate independent reviewer files")
    reviewer_a, first = reviews(review_a, study.inputs)
    reviewer_b, second = reviews(review_b, study.inputs)
    if reviewer_a.casefold() == reviewer_b.casefold():
        raise EvaluationError("Two independent reviewer identities are required")
    cost = ScoringCost.model_validate(strict_json(cost_path.read_bytes()))
    if not cost.confirmed:
        raise EvaluationError("The operator must confirm actual zero cost")
    counts = dict.fromkeys(("CLEAR", "CONFLICT", "INSUFFICIENT", "valid", "grounded", "no_invention"), 0)
    for case, mapping, proposal, _ in reviewed_rows(study, engine):
        if proposal is None:
            continue
        label = gold[case.case_id]
        a, b = first[case.case_id], second[case.case_id]
        references = {mapping[item] for item in proposal.evidence_ids}
        matches = any(references == set(option) for option in label.reference_options)
        counts["valid"] += 1
        counts["grounded"] += a.grounded and b.grounded
        counts["no_invention"] += a.no_invention and b.no_invention
        if (proposal.status == label.status and proposal.suggested_category == label.category and matches
                and (label.stratum == "CLEAR" or (a.clarification_ok and b.clarification_ok))):
            counts[label.stratum] += 1
    thresholds = {"CLEAR": 22, "CONFLICT": 8, "INSUFFICIENT": 8, "valid": TOTAL,
                  "grounded": TOTAL, "no_invention": TOTAL}
    return {"manifest_sha256": study.fingerprint, "denominator": TOTAL, "counts": counts, "thresholds": thresholds,
            "review_sha256": [digest(path.read_bytes()) for path in (review_a, review_b)],
            "cost_receipt_sha256": digest(cost_path.read_bytes()), "cost_kzt": str(Decimal(cost.amount_kzt)),
            "meets_thresholds": all(counts[name] >= minimum for name, minimum in thresholds.items())}


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for verb in ("freeze", "prepare", "run", "review-packet", "score"):
        subcommand = commands.add_parser(verb)
        subcommand.add_argument("--inputs", type=Path, required=True)
        subcommand.add_argument("--manifest", type=Path, required=True)
        if verb != "freeze":
            subcommand.add_argument("--manifest-sha256", required=True)
        if verb in ("freeze", "score"):
            subcommand.add_argument("--gold", type=Path, required=True)
        if verb in ("prepare", "run"):
            subcommand.add_argument("--tpm", type=int, default=TPM)
            subcommand.add_argument("--tpd", type=int, default=TPD)
            subcommand.add_argument("--preflight-report", type=Path, required=True)
        if verb == "run":
            subcommand.add_argument("--authorize-live", action="store_true")
            subcommand.add_argument("--max-cases", type=int, required=True, choices=range(1, TOTAL + 1))
        if verb == "score":
            for argument in ("--review-a", "--review-b", "--cost"):
                subcommand.add_argument(argument, type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "freeze":
            print(freeze(args.inputs, args.gold, args.manifest))
            return
        study = load_study(args.inputs, args.manifest, args.manifest_sha256)
        if args.action == "prepare":
            verified = preflight(study, args.tpm, args.tpd)
            with args.preflight_report.open("xb") as report:
                report.write(canonical(verified))
            return
        if args.action == "run":
            verified = preflight(study, args.tpm, args.tpd)
            if strict_json(args.preflight_report.read_bytes()) != verified:
                raise EvaluationError("Saved preflight report differs from current captured requests")
            print(canonical(run_cases(study, verified, authorized=args.authorize_live, max_cases=args.max_cases))
                  .decode("utf-8"), end="")
            return
        if args.action == "review-packet":
            print(review_packet(study, quota_engine()))
            return
        print(canonical(score(study, quota_engine(), args.gold, args.review_a, args.review_b, args.cost))
              .decode("utf-8"), end="")
    except EvaluationError as exc:
        parser.exit(2, f"Evaluation stopped: {exc}\n")
    except (OSError, ValueError):
        parser.exit(2, "Evaluation stopped: invalid private artifact or configuration.\n")
    except Exception as exc:
        parser.exit(2, f"Evaluation stopped ({type(exc).__name__}); inspect the private ledger locally.\n")


if __name__ == "__main__":
    main()
