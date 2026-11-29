"""Add token-scoped grants for restricted history read access."""

from alembic import op
from sqlalchemy import text


revision = "0005_history_read_grants"
down_revision = "0004_groq_quota"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE actors DROP CONSTRAINT actors_roles_check,
        ADD CONSTRAINT actors_roles_check CHECK (
            cardinality(roles) > 0 AND roles <@ ARRAY['MASTER','MAINTAINER','OPERATOR','HISTORY_READER']
            AND (NOT 'HISTORY_READER'=ANY(roles) OR roles = ARRAY['HISTORY_READER'])
        )
    """)
    op.execute("""
        CREATE TABLE history_read_grants (
            access_token_id uuid NOT NULL REFERENCES access_tokens(id),
            bundle_sha256 char(64) NOT NULL CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
            expires_at timestamptz NOT NULL,
            revoked_at timestamptz,
            PRIMARY KEY (access_token_id, bundle_sha256)
        )
    """)
    op.create_index("history_import_shifts_shift_id_idx", "history_import_shifts", ["shift_id"])


def downgrade():
    if op.get_bind().scalar(text(
        "SELECT EXISTS(SELECT 1 FROM actors WHERE roles && ARRAY['OPERATOR','HISTORY_READER'])"
    )):
        raise RuntimeError("Restore the pre-upgrade backup or archive new-role credentials before downgrade")
    op.drop_index("history_import_shifts_shift_id_idx", table_name="history_import_shifts")
    op.drop_table("history_read_grants")
    op.execute("""
        ALTER TABLE actors DROP CONSTRAINT actors_roles_check,
        ADD CONSTRAINT actors_roles_check CHECK (
            cardinality(roles) > 0 AND roles <@ ARRAY['MASTER','MAINTAINER']
        )
    """)
