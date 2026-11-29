"""Local database administration for ShiftLens."""

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import text

from backend.app import persistence
from backend.app.imports import ImportValidationError, load_history, load_shift


def create_actor(engine, role, token=None):
    actor_id = uuid4() if token else uuid5(NAMESPACE_URL, "shiftlens-ai/local-s01-seed")
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO actors (id,label,roles,is_active) VALUES (:id,:role,ARRAY[:role],true) "
            "ON CONFLICT (id) DO NOTHING"
        ), {"id": actor_id, "role": role})
        if token:
            connection.execute(text(
                "INSERT INTO access_tokens (id,actor_id,token_sha256,issued_at,expires_at) "
                "VALUES (:id,:actor,:digest,now(),now()+interval '1 hour')"
            ), {"id": uuid4(), "actor": actor_id, "digest": sha256(token.encode()).hexdigest()})
    return actor_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    seed = commands.add_parser("seed")
    seed.add_argument("csv_directory", type=Path)
    history = commands.add_parser("import-history")
    history.add_argument("csv_directory", type=Path)
    issue = commands.add_parser("issue-token")
    issue.add_argument("role", choices=("MASTER", "MAINTAINER"))
    args = parser.parse_args()
    engine = persistence.engine_from_env()
    if not persistence.schema_ready(engine):
        parser.exit(1, "Apply the PostgreSQL migrations first.\n")
    if args.action == "issue-token":
        token = token_urlsafe(32)
        create_actor(engine, args.role, token)
        print(token)
        return
    if args.action == "import-history":
        token = os.environ.get("SHIFTLENS_HISTORY_MAINTAINER_TOKEN")
        actor = persistence.lookup_actor(engine, token) if token else None
        if not actor or "MAINTAINER" not in actor["roles"]:
            parser.exit(1, "Set an active MAINTAINER token in SHIFTLENS_HISTORY_MAINTAINER_TOKEN.\n")
        try:
            archive = load_history(args.csv_directory)
            payload, _ = persistence.store_history_import(engine, archive, actor["id"])
        except ImportValidationError as exc:
            parser.exit(1, json.dumps({"issues": [asdict(issue) for issue in exc.issues]}) + "\n")
        except persistence.ImportConflict:
            parser.exit(1, "IMPORT_SOURCE_CONFLICT\n")
        except PermissionError:
            parser.exit(1, "Historical import requires an active MAINTAINER.\n")
        print(json.dumps(payload))
        return
    bundle = load_shift(args.csv_directory)
    if (bundle.shift.machine_id, bundle.shift.shift_id) != ("TPA-01", "S01"):
        parser.exit(1, "Local demo seed accepts only TPA-01/S01.\n")
    payload, created = persistence.store_import(engine, bundle, create_actor(engine, "MAINTAINER"))
    print(json.dumps({**payload, "created": created}))


if __name__ == "__main__":
    main()
