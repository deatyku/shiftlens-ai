"""Narrow, separately approved Groq allowance for the local jury demonstration."""

from base64 import urlsafe_b64encode
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import text

from backend.app.groq_access import _unique_json_fields


PURPOSE = "demo-stop-classification"
PROMPT_VERSION = "groq-evidence-first-v2-demo"
# The historical reader still identifies the previous immutable acceptance.
ACCEPTANCE_WINDOW = "groq-demo-evidence-v2-acceptance"
ACCEPTANCE_WINDOW_PREFIX = "groq-demo-accept-v3-"
JURY_DAYS = (date(2026, 12, 2), date(2026, 12, 3))
LOCAL_ZONE = timezone(timedelta(hours=5))
S01_BUNDLE = "e21189c0df7b4dc4e7d1bfb99ea8c1b2f4c8a444a2a6484a571dce9b48e1938d"
FIXTURE_BUNDLE = "796a41dcd55b5612a44eb0efbdedbc1ad362044694e426752b2925acac7fc64b"
EVENTS = {"S01-D0": (S01_BUNDLE, 5396), "S01-D2": (S01_BUNDLE, 5363), "DEMO-D0": (FIXTURE_BUNDLE, 5270)}
ACCEPTANCE_CHECKS = {"supported_cause", "needs_review", "master_decision", "unchanged_metrics",
                     "unauthorized_denied", "quota_denied"}


class DemoNotAllowed(Exception):
    pass


class Permit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: Literal["demo-stop-classification"]
    stage: Literal["acceptance", "jury"]
    contract_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_by: str = Field(min_length=1, max_length=120)
    starts_at: AwareDatetime
    expires_at: AwareDatetime
    events: list[str] = Field(min_length=1, max_length=len(EVENTS))
    acceptance_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("starts_at", "expires_at", mode="before")
    @classmethod
    def explicit_time(cls, value):
        if not isinstance(value, str):
            raise ValueError("Provide an ISO 8601 timestamp with UTC offset")
        return datetime.fromisoformat(value)


class Acceptance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    accepted_by: str = Field(min_length=1, max_length=120)
    amount_kzt: Literal["0"]
    checks: dict[str, StrictBool]
    analysis_ids: list[UUID] = Field(min_length=len(EVENTS), max_length=len(EVENTS))


@dataclass(frozen=True)
class AuthorizedDemo:
    permit: Permit
    permit_sha256: str
    window: str
    until: datetime


def acceptance_window(contract):
    if not re.fullmatch(r"[0-9a-f]{64}", contract):
        return None
    # Use the complete digest within the reconciliation CLI's 64-character identifier limit.
    return ACCEPTANCE_WINDOW_PREFIX + urlsafe_b64encode(bytes.fromhex(contract)).decode("ascii").rstrip("=")


def quota_window(stage, now, contract=""):
    day = now.astimezone(LOCAL_ZONE).date()
    if stage == "acceptance" and day < JURY_DAYS[0]:
        return acceptance_window(contract)
    if stage == "jury" and day in JURY_DAYS:
        return f"groq-demo-evidence-v2-{day:%Y%m%d}"
    return None


def fingerprint(product_fingerprint):
    root = Path(__file__).resolve().parents[2]
    paths = ("backend/app/groq_demo.py", "backend/app/stop_evidence.py", "backend/app/persistence.py",
             "frontend/src/App.tsx", "frontend/src/api.ts", f"docs/ai/prompts/{PROMPT_VERSION}.txt",
             "scripts/evidence-first-browser.cjs", "scripts/read_evidence_first.py")
    manifest = [product_fingerprint, *(sha256((root / path).read_bytes()).hexdigest() for path in paths)]
    return sha256("\n".join(manifest).encode()).hexdigest()


def stage_allows(authorization, record):
    if authorization.permit.stage == "jury":
        return True
    try:
        raw = Path(os.environ["SHIFTLENS_GROQ_DEMO_STAGE"]).read_bytes()
        stage = json.loads(raw, object_pairs_hook=_unique_json_fields)
        return stage == {"permit_sha256": authorization.permit_sha256, "event": record}
    except (OSError, ValueError, KeyError, RecursionError):
        return False


def record_acceptance_response(event_alias, response, key):
    folder = os.getenv("SHIFTLENS_GROQ_DEMO_PROVIDER_DIR")
    if not folder:
        return
    name = str(UUID(event_alias)) + ".json"
    document = {"http_status": response.status_code, "headers": {
        name: value for name, value in response.headers.items()
        if name.startswith("x-ratelimit-") or name in {"x-request-id", "retry-after"}
    }}
    if response.is_success:
        try:
            envelope = json.loads(response.content, object_pairs_hook=_unique_json_fields)
            choice = envelope["choices"][0]
            document.update(response_id=envelope.get("id"), model=envelope.get("model"), usage=envelope.get("usage"),
                            content=choice["message"]["content"], finish_reason=choice["finish_reason"])
        except (ValueError, TypeError, IndexError, KeyError, AttributeError):
            document["error"] = "UNEXPECTED_PROVIDER_ENVELOPE"
    raw = json.dumps(document, ensure_ascii=False, indent=2)
    if key in raw or key in response.text:
        raise ValueError("Unsafe provider observation")
    with (Path(folder) / name).open("x", encoding="utf-8") as output:
        output.write(raw + "\n")


def _pinned_json(path, pin):
    data = Path(path).read_bytes()
    if sha256(data).hexdigest() != pin:
        raise ValueError("Unpinned demo document")
    return json.loads(data, object_pairs_hook=_unique_json_fields)


def _accepted(connection, permit, model):
    report = Acceptance.model_validate(_pinned_json(os.environ["SHIFTLENS_GROQ_DEMO_ACCEPTANCE"],
                                                    permit.acceptance_sha256))
    checks = report.checks
    ids = set(report.analysis_ids)
    if (report.contract_sha256 != permit.contract_sha256 or not report.accepted_by.strip()
            or set(checks) != ACCEPTANCE_CHECKS or any(checks[k] is not True for k in ACCEPTANCE_CHECKS)
            or len(ids) != len(EVENTS)):
        return False
    rows = connection.execute(text("""
        SELECT a.id, s.record_id, a.status, a.suggested_category
        FROM ai_analyses a JOIN analysis_requests r ON r.analysis_id=a.id
        JOIN groq_quota_attempts q ON q.id=r.id
        JOIN stop_events e ON e.id=a.event_id JOIN state_intervals s ON s.id=e.state_interval_id
        WHERE a.id=ANY(:ids) AND a.result_origin='MODEL' AND a.actual_provider='groq'
          AND a.model=:model AND q.quota_window=:window AND q.state='COMPLETED' AND NOT q.blocked
          AND q.reason LIKE :contract
    """), {"ids": list(ids), "model": model, "window": acceptance_window(permit.contract_sha256),
           "contract": f"DEMO:{permit.contract_sha256}:%"}).all()
    expected = {"S01-D0": ("SUGGESTED", "BREAKDOWN"), "S01-D2": ("SUGGESTED", "MATERIAL_WAIT"),
                "DEMO-D0": ("NEEDS_REVIEW", None)}
    return len(rows) == len(expected) and {row[1]: (row[2], row[3]) for row in rows} == expected


def authorize(connection, product_fingerprint, model, *, now=None):
    if os.getenv("SHIFTLENS_GROQ_FREE_CONFIRMED") != "1":
        return None
    now = now or datetime.now(UTC)
    pin = os.getenv("SHIFTLENS_GROQ_DEMO_PERMIT_SHA256", "")
    try:
        if not re.fullmatch(r"[0-9a-f]{64}", pin):
            return None
        permit = Permit.model_validate(_pinned_json(os.environ["SHIFTLENS_GROQ_DEMO_PERMIT"], pin))
        window = quota_window(permit.stage, now, permit.contract_sha256)
        usage_time = datetime.fromisoformat(os.environ["SHIFTLENS_GROQ_DEMO_USAGE_AT"])
        usage_ref = os.environ["SHIFTLENS_GROQ_DEMO_USAGE_REF"]
        if (not window or permit.contract_sha256 != fingerprint(product_fingerprint)
                or not permit.approved_by.strip() or not permit.starts_at <= now < permit.expires_at
                or permit.expires_at - permit.starts_at > timedelta(hours=24)
                or quota_window(permit.stage, permit.starts_at, permit.contract_sha256) != window
                or quota_window(permit.stage, permit.expires_at - timedelta(microseconds=1), permit.contract_sha256) != window
                or len(set(permit.events)) != len(permit.events) or not set(permit.events) <= EVENTS.keys()
                or usage_time.tzinfo is None or not timedelta(0) <= now - usage_time < timedelta(hours=2)
                or not re.fullmatch(r"[A-Za-z0-9_.:-]{3,80}", usage_ref)):
            return None
        if permit.stage == "jury" and (not permit.acceptance_sha256 or not _accepted(connection, permit, model)):
            return None
        if permit.stage == "acceptance" and permit.acceptance_sha256 is not None:
            return None
        return AuthorizedDemo(permit, pin, window, min(permit.expires_at, usage_time + timedelta(hours=2)))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None
