"""Create the normalized P0 import, access and review tables."""

from alembic import op

revision = "0001_phase3"
down_revision = None
branch_labels = None
depends_on = None

TABLES = {
    "actors": """id uuid PRIMARY KEY, label text NOT NULL,
        roles text[] NOT NULL CHECK (cardinality(roles) > 0 AND roles <@ ARRAY['MASTER', 'MAINTAINER']),
        is_active boolean NOT NULL DEFAULT true""",
    "access_tokens": """id uuid PRIMARY KEY, actor_id uuid NOT NULL REFERENCES actors(id),
        token_sha256 char(64) NOT NULL UNIQUE CHECK (token_sha256 ~ '^[0-9a-f]{64}$'),
        issued_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
        revoked_at timestamptz, CHECK (expires_at > issued_at)""",
    "machines": "id text PRIMARY KEY CHECK (id <> '')",
    "imports": """id uuid PRIMARY KEY, actor_id uuid NOT NULL REFERENCES actors(id),
        bundle_sha256 char(64) NOT NULL CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
        imported_at timestamptz NOT NULL DEFAULT now()""",
    "source_files": """import_id uuid REFERENCES imports(id), filename text CHECK (filename IN
        ('shifts.csv', 'states.csv', 'cycles.csv', 'messages.csv', 'notes.csv', 'quality.csv', 'planned_breaks.csv')),
        sha256 char(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'), content bytea NOT NULL,
        PRIMARY KEY (import_id, filename)""",
    "shifts": """id uuid PRIMARY KEY, import_id uuid NOT NULL UNIQUE REFERENCES imports(id),
        machine_id text NOT NULL REFERENCES machines(id), source_shift_id text NOT NULL,
        product text NOT NULL, start_at timestamptz NOT NULL, end_at timestamptz NOT NULL,
        source_utc_offset_minutes smallint NOT NULL CHECK (source_utc_offset_minutes BETWEEN -1439 AND 1439),
        planned_seconds bigint NOT NULL CHECK (planned_seconds > 0),
        ideal_cycle_s numeric NOT NULL CHECK (ideal_cycle_s > 0),
        active_cavities integer NOT NULL CHECK (active_cavities > 0),
        target_good bigint NOT NULL CHECK (target_good >= 0),
        UNIQUE (machine_id, source_shift_id), CHECK (end_at > start_at)""",
    "state_intervals": """id uuid PRIMARY KEY, shift_id uuid NOT NULL REFERENCES shifts(id),
        record_id text NOT NULL, start_at timestamptz NOT NULL, end_at timestamptz NOT NULL,
        kind text NOT NULL CHECK (kind IN ('RUN', 'STOP', 'BREAK', 'NO_SIGNAL')),
        UNIQUE (shift_id, record_id), UNIQUE (id, shift_id), CHECK (end_at > start_at)""",
    "planned_breaks": """shift_id uuid REFERENCES shifts(id), start_at timestamptz,
        end_at timestamptz NOT NULL, PRIMARY KEY (shift_id, start_at), CHECK (end_at > start_at)""",
    "cycles": """shift_id uuid REFERENCES shifts(id), cycle_no bigint CHECK (cycle_no > 0),
        end_at timestamptz NOT NULL, duration_s bigint NOT NULL CHECK (duration_s > 0),
        produced bigint NOT NULL CHECK (produced >= 0), PRIMARY KEY (shift_id, cycle_no)""",
    "quality_summaries": """shift_id uuid PRIMARY KEY REFERENCES shifts(id),
        scope text NOT NULL CHECK (scope IN ('whole_shift', 'observed_cycles_only')),
        produced bigint NOT NULL, rejected bigint NOT NULL CHECK (rejected >= 0 AND rejected <= produced)""",
    "source_evidence": """shift_id uuid REFERENCES shifts(id), record_id text,
        kind text NOT NULL, message_at timestamptz, start_at timestamptz, end_at timestamptz,
        body text NOT NULL, PRIMARY KEY (shift_id, record_id),
        CHECK ((kind = 'CONTROLLER_MESSAGE' AND message_at IS NOT NULL AND start_at IS NULL AND end_at IS NULL)
            OR (kind = 'SUPERVISOR_NOTE' AND message_at IS NULL AND start_at IS NOT NULL
                AND end_at IS NOT NULL AND end_at > start_at))""",
    "stop_events": """id uuid PRIMARY KEY, shift_id uuid NOT NULL REFERENCES shifts(id),
        state_interval_id uuid NOT NULL UNIQUE, decision_version integer NOT NULL DEFAULT 0
        CHECK (decision_version >= 0), UNIQUE (id, shift_id),
        FOREIGN KEY (state_interval_id, shift_id) REFERENCES state_intervals(id, shift_id)""",
    "stop_evidence": """event_id uuid, shift_id uuid NOT NULL, record_id text,
        PRIMARY KEY (event_id, record_id), FOREIGN KEY (event_id, shift_id) REFERENCES stop_events(id, shift_id),
        FOREIGN KEY (shift_id, record_id) REFERENCES source_evidence(shift_id, record_id)""",
    "stop_decisions": """event_id uuid REFERENCES stop_events(id), version integer CHECK (version > 0),
        actor_id uuid NOT NULL REFERENCES actors(id),
        category text NOT NULL CHECK (category IN ('BREAKDOWN','CHANGEOVER','MATERIAL_WAIT','OTHER')),
        comment varchar(500), decided_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (event_id, version)""",
    "ai_analyses": """id uuid PRIMARY KEY, event_id uuid NOT NULL REFERENCES stop_events(id),
        actor_id uuid NOT NULL REFERENCES actors(id), requested_provider text NOT NULL,
        actual_provider text, model text, analyzed_at timestamptz NOT NULL, prompt_version text NOT NULL,
        result_origin text NOT NULL CHECK (result_origin IN ('MODEL','SYSTEM')),
        status text NOT NULL CHECK (status IN ('SUGGESTED','NEEDS_REVIEW','PROVIDER_UNAVAILABLE','INVALID_RESPONSE')),
        suggested_category text CHECK (suggested_category IN ('BREAKDOWN','CHANGEOVER','MATERIAL_WAIT','OTHER')),
        explanation text, error_code text, UNIQUE (id, event_id),
        CHECK ((status = 'SUGGESTED') = (suggested_category IS NOT NULL)),
        CHECK ((status IN ('SUGGESTED','NEEDS_REVIEW')) = (explanation IS NOT NULL)),
        CHECK ((status IN ('PROVIDER_UNAVAILABLE','INVALID_RESPONSE')) = (error_code IS NOT NULL)),
        CHECK (result_origin <> 'MODEL' OR (actual_provider IS NOT NULL AND model IS NOT NULL
            AND status IN ('SUGGESTED','NEEDS_REVIEW')))""",
    "ai_evidence": """analysis_id uuid, event_id uuid NOT NULL, record_id text,
        use_kind text CHECK (use_kind IN ('INPUT','CITED')), PRIMARY KEY (analysis_id, record_id, use_kind),
        FOREIGN KEY (analysis_id, event_id) REFERENCES ai_analyses(id, event_id),
        FOREIGN KEY (event_id, record_id) REFERENCES stop_evidence(event_id, record_id)""",
}


def upgrade():
    for name, columns in TABLES.items():
        op.execute(f"CREATE TABLE {name} ({columns})")
    op.create_index("ix_states_shift_start", "state_intervals", ["shift_id", "start_at"])
    op.create_index("ix_cycles_shift_end", "cycles", ["shift_id", "end_at"])
    op.create_index("ix_stop_events_shift", "stop_events", ["shift_id"])
    op.create_index("ix_stop_evidence_source", "stop_evidence", ["shift_id", "record_id"])
    op.execute("CREATE INDEX ix_ai_analyses_event_time ON ai_analyses (event_id, analyzed_at DESC, id)")


def downgrade():
    for name in reversed(TABLES):
        op.drop_table(name)
