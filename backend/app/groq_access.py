"""Server-owned cloud permissions and fingerprint of the evidence selection path."""

import ast
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, field_validator
from sqlalchemy import text


SELECTION_VERSION = "stop-evidence-selection-v1"
CLOUD_GRANTS_ENV = "SHIFTLENS_GROQ_CLOUD_GRANTS"
_APP = Path(__file__).resolve().parent
# Narrow evidence modules are pinned in full, with the entry points that can change their inputs or visibility.
_SELECTION_MODULES = ("imports/__init__.py", "imports/evidence.py", "imports/models.py", "stop_evidence.py", "groq_access.py")
_SELECTION_GLUE = {
    "imports/loader.py": ("SCHEMAS", "TIMESTAMP", "match_stops", "read_csv", "timestamp", "interval",
                          "require_shift", "state_timeline", "load_shift", "load_shift_files", "load_history",
                          "load_history_files", "_read_tables", "_source_digest", "_validate_shift", "_load_history"),
    "persistence.py": ("_SHIFT_QUERY", "_access", "_get_shift", "_local", "_rows", "_row", "_role",
                       "store_import", "_store_import", "_store_normalized", "store_history_import", "read_stop",
                       "read_evidence", "store_evidence"),
}


def selection_fingerprint() -> str:
    manifest = {filename: sha256((_APP / filename).read_text(encoding="utf-8").encode()).hexdigest()
                for filename in _SELECTION_MODULES}
    for filename, names in _SELECTION_GLUE.items():
        source = (_APP / filename).read_text(encoding="utf-8")
        selected = {}
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef) and node.name in names:
                selected[node.name] = ast.get_source_segment(source, node)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in names:
                        selected[target.id] = ast.get_source_segment(source, node)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound = alias.asname or alias.name
                    if bound in names:
                        selected[bound] = ast.get_source_segment(source, node)
        if selected.keys() != set(names):
            raise ValueError("Evidence selection fingerprint is incomplete")
        manifest[filename] = sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()
    digest = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    return f"{SELECTION_VERSION}:{digest}"


class CloudGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    bundle_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider: Literal["groq"]
    model: str = Field(min_length=1, max_length=120)
    purpose: Literal["stop-classification", "demo-stop-classification"]
    approved_by: str = Field(min_length=1, max_length=120)
    expires_at: AwareDatetime

    @field_validator("expires_at", mode="before")
    @classmethod
    def explicit_expiry(cls, value):
        if not isinstance(value, str):
            raise ValueError("Cloud grant expiry must be a timestamp")
        return datetime.fromisoformat(value)


_GRANTS = TypeAdapter(list[CloudGrant])


def _unique_json_fields(fields):
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("Duplicate cloud grant field")
    return result


def _server_grants():
    try:
        return _GRANTS.validate_python(json.loads(os.getenv(CLOUD_GRANTS_ENV, "[]"),
                                                 object_pairs_hook=_unique_json_fields), strict=True)
    except (ValueError, TypeError, RecursionError):
        return []


def _source_bundle_sha256(connection, event_id, actor_id):
    rows = connection.execute(text("""
        SELECT i.bundle_sha256 AS shift_digest, original.count AS original_count,
            original.projections, b.bundle_sha256 AS history_digest, archived.count AS archive_count
        FROM stop_events e
        JOIN shifts s ON s.id=e.shift_id
        JOIN imports i ON i.id=s.import_id
        JOIN actors a ON a.id=:actor AND a.is_active AND 'MASTER'=ANY(a.roles)
        JOIN LATERAL (
            SELECT count(*) AS count, count(*) FILTER (WHERE source_kind='SHIFT_PROJECTION') AS projections
            FROM source_files WHERE import_id=i.id
        ) original ON true
        LEFT JOIN history_import_shifts h ON h.shift_id=s.id
        LEFT JOIN history_import_batches b ON b.id=h.batch_id
        LEFT JOIN LATERAL (
            SELECT count(*) AS count FROM history_import_files WHERE batch_id=b.id
        ) archived ON true
        WHERE e.id=:event
    """), {"event": event_id, "actor": actor_id}).mappings().all()
    if len(rows) != 1 or rows[0]["original_count"] != 7:
        return None
    origin = rows[0]
    if origin["history_digest"] is not None:
        return origin["history_digest"] if origin["archive_count"] == 7 and origin["projections"] in (0, 7) else None
    return origin["shift_digest"] if origin["projections"] == 0 else None


def cloud_allowed(connection, event_id, actor, provider, model, purpose, *, now=None, required_bundle=None) -> bool:
    """Match a private, expiring grant to authoritative event provenance and an active MASTER."""
    if not actor or "MASTER" not in (actor.get("roles") or ()):
        return False
    checked_at = datetime.now(timezone.utc) if now is None else now
    allowed_digests = {grant.bundle_sha256 for grant in _server_grants()
                       if (grant.provider, grant.model, grant.purpose) == (provider, model, purpose)
                       and grant.expires_at > checked_at}
    if required_bundle is not None:
        allowed_digests.intersection_update({required_bundle})
    return bool(allowed_digests and _source_bundle_sha256(connection, event_id, actor["id"]) in allowed_digests)
