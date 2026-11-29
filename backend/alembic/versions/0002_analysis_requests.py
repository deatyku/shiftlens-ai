"""Record analysis request identities and reserve free quota before transport."""

from alembic import op


revision = "0002_analysis_requests"
down_revision = "0001_phase3"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE analysis_requests (
            id uuid PRIMARY KEY,
            actor_id uuid NOT NULL REFERENCES actors(id),
            event_id uuid NOT NULL REFERENCES stop_events(id),
            idempotency_key uuid NOT NULL,
            analysis_id uuid UNIQUE,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            quota_window text,
            reserved_tokens integer NOT NULL CHECK (reserved_tokens >= 0),
            quota_blocked boolean NOT NULL DEFAULT false,
            CHECK ((reserved_tokens > 0) = (quota_window IS NOT NULL)),
            UNIQUE (actor_id, event_id, idempotency_key),
            FOREIGN KEY (analysis_id, event_id) REFERENCES ai_analyses(id, event_id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_analysis_requests_quota ON analysis_requests (created_at, quota_window)
        WHERE reserved_tokens > 0
    """)


def downgrade():
    op.drop_table("analysis_requests")
