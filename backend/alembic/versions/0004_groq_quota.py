"""Keep product and evaluation Groq reservations in one durable scope."""

from alembic import op


revision = "0004_groq_quota"
down_revision = "0003_history_batches"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE groq_quota_attempts (
            id uuid PRIMARY KEY,
            quota_window text NOT NULL,
            reserved_tokens integer NOT NULL CHECK (reserved_tokens > 0),
            state text NOT NULL CHECK (state IN ('RESERVED','DISPATCHING','COMPLETED','UNKNOWN')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            dispatched_at timestamptz,
            finished_at timestamptz,
            reason text,
            blocked boolean NOT NULL DEFAULT false,
            reconciled_at timestamptz,
            CHECK ((state IN ('COMPLETED','UNKNOWN')) = (finished_at IS NOT NULL)),
            CHECK (state NOT IN ('DISPATCHING','UNKNOWN') OR dispatched_at IS NOT NULL),
            CHECK (state <> 'UNKNOWN' OR blocked),
            CHECK (reconciled_at IS NULL OR blocked)
        )
    """)
    op.execute("""
        CREATE TABLE groq_quota_reconciliations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            operator text NOT NULL,
            quota_window text NOT NULL,
            confirmed_rpm integer NOT NULL CHECK (confirmed_rpm BETWEEN 1 AND 30),
            remaining_requests integer NOT NULL CHECK (remaining_requests BETWEEN 0 AND 1000),
            remaining_tokens integer NOT NULL CHECK (remaining_tokens BETWEEN 0 AND 200000),
            reference text NOT NULL
        )
    """)
    op.execute("""
        INSERT INTO groq_quota_attempts (id, quota_window, reserved_tokens, state, created_at,
                                         dispatched_at, finished_at, reason, blocked)
        SELECT a.id, a.quota_window, a.reserved_tokens,
            CASE WHEN outcome.uncertain THEN 'UNKNOWN' ELSE 'COMPLETED' END,
            a.created_at, a.created_at, coalesce(result.analyzed_at, clock_timestamp()),
            coalesce(result.error_code, CASE WHEN outcome.uncertain THEN 'ANALYSIS_INTERRUPTED' END),
            outcome.uncertain OR a.quota_blocked
        FROM analysis_requests a
        LEFT JOIN ai_analyses result ON a.analysis_id = result.id
        CROSS JOIN LATERAL (SELECT a.analysis_id IS NULL OR coalesce(result.error_code IN
            ('ANALYSIS_INTERRUPTED','PROVIDER_TIMEOUT','PROVIDER_TRANSPORT_ERROR'), false) AS uncertain) outcome
        WHERE a.reserved_tokens > 0
    """)


def downgrade():
    op.drop_table("groq_quota_reconciliations")
    op.drop_table("groq_quota_attempts")
