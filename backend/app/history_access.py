"""History authorization for the intersection of token grants and source bundles."""

from dataclasses import dataclass
import os
from uuid import UUID

from sqlalchemy import text


ALLOWLIST_ENV = "SHIFTLENS_HISTORY_READ_BUNDLE_SHA256"
ALLOWED_GRANT_ROLES = {"OPERATOR", "MASTER", "HISTORY_READER"}
# Hashes of the canonical manifest of the seven verified participant originals per bundle.
APPROVED_BUNDLES = frozenset({
    "e21189c0df7b4dc4e7d1bfb99ea8c1b2f4c8a444a2a6484a571dce9b48e1938d",  # Basic S01
    "91a085ab3268133c87a964b7889cb43f55a405113b6bf6e02b3eb576bf5e75ee",  # Advanced S02–S10
})


def allowlist():
    digests = tuple(entry.strip() for entry in os.getenv(ALLOWLIST_ENV, "").split(","))
    return digests if all(entry in APPROVED_BUNDLES for entry in digests) else ()


# This relation carries the effective grants into the same SQL statement as the shift selection.
_ACTIVE_GRANTS = """
    SELECT g.bundle_sha256
    FROM history_read_grants g
    JOIN access_tokens t ON t.id=g.access_token_id
    JOIN actors a ON a.id=t.actor_id
    WHERE t.id=:history_token AND a.is_active
      AND a.roles && ARRAY['OPERATOR','MASTER','HISTORY_READER']
      AND t.revoked_at IS NULL AND t.issued_at <= statement_timestamp()
      AND t.expires_at > statement_timestamp()
      AND g.revoked_at IS NULL AND g.expires_at > statement_timestamp()
      AND g.bundle_sha256 = ANY(CAST(:allowed_bundles AS text[]))
"""

# A directly imported shift must have complete originals and no competing batch.
# A projection must have exactly one source batch with a complete set of originals.
_RESTRICTED_SHIFTS = f"""
    WITH active_grants AS ({_ACTIVE_GRANTS})
    SELECT s.* FROM shifts s JOIN imports i ON i.id=s.import_id
    JOIN LATERAL (
        SELECT count(*) AS files, count(*) FILTER (WHERE source_kind='SHIFT_ORIGINAL') AS originals,
               count(*) FILTER (WHERE source_kind='SHIFT_PROJECTION') AS projections
        FROM source_files WHERE import_id=i.id
    ) f ON f.files=7
    JOIN LATERAL (
        SELECT count(*) AS batches, min(b.bundle_sha256) AS batch_digest,
               count(*) FILTER (WHERE (SELECT count(*) FROM history_import_files o
                                       WHERE o.batch_id=b.id)=7) AS complete_batches
        FROM history_import_shifts h JOIN history_import_batches b ON b.id=h.batch_id
        WHERE h.shift_id=s.id
    ) origin ON true
    WHERE EXISTS (
        SELECT 1 FROM active_grants g WHERE g.bundle_sha256 = CASE
            WHEN f.originals=7 AND origin.batches=0 THEN i.bundle_sha256
            WHEN f.projections=7 AND origin.batches=1 AND origin.complete_batches=1 THEN origin.batch_digest
        END
    )
"""


@dataclass(frozen=True)
class HistoryScope:
    maintainer: bool
    token_id: UUID | None = None
    digests: tuple[str, ...] = ()

    @property
    def shift_query(self):
        return "SELECT s.* FROM shifts s WHERE true" if self.maintainer else _RESTRICTED_SHIFTS

    @property
    def parameters(self):
        return {} if self.maintainer else {"history_token": self.token_id, "allowed_bundles": list(self.digests)}


def authorize(engine, actor):
    if "MAINTAINER" in actor["roles"]:
        return HistoryScope(maintainer=True)
    digests = allowlist()
    if not digests or ALLOWED_GRANT_ROLES.isdisjoint(actor["roles"]):
        return None
    scope = HistoryScope(maintainer=False, token_id=actor["token_id"], digests=digests)
    with engine.connect() as connection:
        return scope if connection.scalar(text(f"SELECT EXISTS ({_ACTIVE_GRANTS})"), scope.parameters) else None
