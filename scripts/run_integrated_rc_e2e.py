"""Run the accepted RC on disposable local PostgreSQL schemas."""
from argparse import ArgumentParser
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from secrets import token_urlsafe

from sqlalchemy import create_engine, make_url

from backend.app import persistence
from backend.app.history_access import APPROVED_BUNDLES, ALLOWLIST_ENV
from backend.app.imports import load_history, load_shift
from backend.app.local_admin import create_actor
from scripts.manage_history_access import grant, issue
from scripts.run_master_e2e import conflict_bundle, isolated_schema, run_browser


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--screenshots", type=Path, required=True)
    args = parser.parse_args()
    url = make_url(os.environ["POSTGRES_TEST_URL"])
    if (url.get_backend_name() != "postgresql" or url.host not in {"localhost", "127.0.0.1", "::1"}
            or url.database != args.database or args.database == "shiftlens"
            or {"host", "hostaddr", "service", "options"} & url.query.keys()):
        parser.error("Use the explicitly named disposable local test database.")
    if any(os.getenv(key) for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "SHIFTLENS_GROQ_ADMISSION")):
        parser.error("Remove real model configuration for offline regression.")
    basic = load_shift(Path(os.environ["S01_CSV_DIR"]))
    advanced = load_history(Path(os.environ["HISTORY_CSV_DIR"]))
    if {basic.bundle_sha256, advanced.bundle_sha256} != APPROVED_BUNDLES:
        parser.error("Expected the two authorized original participant bundles.")
    args.screenshots.mkdir(parents=True, exist_ok=True)
    os.environ[ALLOWLIST_ENV] = ",".join(sorted(APPROVED_BUNDLES))
    server = create_engine(url, hide_parameters=True)
    try:
        with (isolated_schema(server, url, "rc_browser") as (engine, scoped),
              isolated_schema(server, url, "phase4_conflict") as (fixture, fixture_url)):
            maintainer = create_actor(engine, "MAINTAINER")
            seed, _ = persistence.store_import(engine, basic, maintainer)
            result, _ = persistence.store_history_import(engine, advanced, maintainer)
            assert len(result["shifts"]) == 9
            now = datetime.now(timezone.utc)
            reader = token_urlsafe(32)
            with engine.begin() as conn:
                token_id = issue(conn, "HISTORY_READER", "Local RC browser reader", now, now + timedelta(hours=1), reader)
                for digest in APPROVED_BUNDLES:
                    grant(conn, token_id, digest, now + timedelta(hours=1))
            os.environ["SHIFTLENS_HISTORY_READER_TOKEN"] = reader
            os.environ["SHIFTLENS_HISTORY_SCREENSHOTS_DIR"] = str(args.screenshots.resolve())
            synthetic = conflict_bundle()
            persistence.store_import(fixture, synthetic, create_actor(fixture, "MAINTAINER"))
            try:
                run_browser(engine, scoped, seed, basic, fixture, fixture_url, synthetic, args.screenshots.resolve())
            finally:
                os.environ.pop("SHIFTLENS_HISTORY_READER_TOKEN", None)
    finally:
        server.dispose()


if __name__ == "__main__":
    main()
