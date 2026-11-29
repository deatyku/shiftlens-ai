"""Keep historical batch originals separate from per-shift projections."""

from alembic import op


revision = "0003_history_batches"
down_revision = "0002_analysis_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE source_files ADD COLUMN source_kind text NOT NULL DEFAULT 'SHIFT_ORIGINAL'
        CHECK (source_kind IN ('SHIFT_ORIGINAL', 'SHIFT_PROJECTION'))
    """)
    op.execute("""
        CREATE TABLE history_import_batches (
            id uuid PRIMARY KEY,
            actor_id uuid NOT NULL REFERENCES actors(id),
            bundle_sha256 char(64) NOT NULL UNIQUE CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
            imported_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE history_import_files (
            batch_id uuid REFERENCES history_import_batches(id),
            filename text CHECK (filename IN ('shifts.csv', 'states.csv', 'cycles.csv',
                'messages.csv', 'notes.csv', 'quality.csv', 'planned_breaks.csv')),
            sha256 char(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            content bytea NOT NULL,
            PRIMARY KEY (batch_id, filename)
        )
    """)
    op.execute("""
        CREATE TABLE history_import_shifts (
            batch_id uuid REFERENCES history_import_batches(id),
            shift_id uuid REFERENCES shifts(id),
            PRIMARY KEY (batch_id, shift_id)
        )
    """)


def downgrade():
    op.drop_table("history_import_shifts")
    op.drop_table("history_import_files")
    op.drop_table("history_import_batches")
    op.drop_column("source_files", "source_kind")
