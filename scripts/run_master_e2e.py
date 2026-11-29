"""Run the live browser workflow against an isolated PostgreSQL schema."""

import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from shutil import which
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app import analysis, persistence
from backend.app.imports import load_shift, load_shift_files
from backend.app.local_admin import create_actor


CONFLICT_MESSAGE = "Подача смеси остановилась из-за пустого накопителя, настройки не менялись"
CONFLICT_NOTE = "Смесь оставалась в накопителе. Цикл поставили на паузу только для перенастройки дозатора по новому заданию"
CONFLICT_EXPLANATION = "Свидетельства расходятся. Уточните наличие смеси и причину перенастройки дозатора."


def conflict_bundle():
    def at(time):
        return f"2026-01-01T{time}+05:00"

    stop_start, stop_end, shift_end = map(at, ("10:00:00", "10:12:00", "10:24:00"))
    tables = {
        "shifts": ("product start end planned_seconds ideal_cycle_s active_cavities target_good",
                   [("Синтетическая деталь", stop_start, shift_end, 1440, 720, 1, 1)]),
        "states": ("record_id start end state", [("P0-CONFLICT-01", stop_start, stop_end, "STOP"),
                                                 ("P0-CONFLICT-01-RUN", stop_end, shift_end, "RUN")]),
        "planned_breaks": ("start end", []),
        "cycles": ("cycle_no end duration_s produced", [(1, shift_end, 720, 1)]),
        "quality": ("scope produced rejected", [("whole_shift", 1, 0)]),
        "messages": ("record_id time message", [("P0-CONFLICT-01-M", at("10:00:05"), CONFLICT_MESSAGE)]),
        "notes": ("record_id start end comment",
                  [("P0-CONFLICT-01-N", at("10:01:00"), at("10:10:00"), CONFLICT_NOTE)]),
    }
    files = {}
    for name, (columns, rows) in tables.items():
        stream = StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(("machine_id", "shift_id", *columns.split()))
        writer.writerows(("TPA-01", "S01", *row) for row in rows)
        files[f"{name}.csv"] = stream.getvalue().encode("utf-8")
    return load_shift_files(files)


def serve_conflict(port):
    import uvicorn
    from backend.app.groq_quota import reconcile

    url = make_url(os.environ["DATABASE_URL"])
    options = str(url.query.get("options", ""))
    if (url.host not in {"127.0.0.1", "localhost", "::1"}
            or not options.startswith("-csearch_path=phase4_conflict_")
            or os.environ.get("PUBLIC_BUNDLE_SHA256") != conflict_bundle().bundle_sha256):
        raise RuntimeError("The offline provider stub requires the isolated synthetic test environment")
    budget = analysis.Budget("synthetic-fixture-key", "p0-conflict-01", 1, 8000,
                             datetime.now(timezone.utc) + timedelta(minutes=15), rpm=1)
    with persistence.engine_from_env().begin() as connection:
        reconcile(connection, operator="e2e-fixture", window=budget.window, confirmed_rpm=1,
                  remaining_requests=1, remaining_tokens=8000, reference="offline-fixture")

    async def reply(payload, _prompt, _budget):
        evidence = payload["evidence"]
        expected = {"CONTROLLER_MESSAGE": CONFLICT_MESSAGE, "SUPERVISOR_NOTE": CONFLICT_NOTE}
        if len(evidence) != 2 or {item["source_type"]: item["text"] for item in evidence} != expected:
            raise AssertionError("The offline stub accepts only the P0-CONFLICT-01 evidence")
        return analysis.ProviderReply(json.dumps({
            "event_id": payload["event_id"], "suggested_category": None,
            "status": "NEEDS_REVIEW", "explanation": CONFLICT_EXPLANATION,
            "evidence_ids": [item["evidence_id"] for item in evidence], "requires_review": True,
        }, ensure_ascii=False), analysis.MODEL)

    with (patch.object(analysis, "budget_from_environment", return_value=budget),
          patch.object(analysis, "cloud_allowed", return_value=True),
          patch.object(analysis, "_groq_request", side_effect=reply)):
        uvicorn.run("backend.app.main:app", host="127.0.0.1", port=port, log_level="warning")


def wait_ready(url, process):
    deadline = monotonic() + 15
    while monotonic() < deadline and process.poll() is None:
        try:
            with urlopen(url + "/readyz", timeout=1) as response:
                if response.status == 200:
                    return
        except URLError:
            sleep(0.2)
    raise RuntimeError("Isolated API did not start")


def expired_token(engine, actor):
    token = token_urlsafe(32)
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO access_tokens (id,actor_id,token_sha256,issued_at,expires_at) "
            "VALUES (:id,:actor,:digest,now()-interval '2 hours',now()-interval '1 hour')"
        ), {"id": uuid4(), "actor": actor, "digest": sha256(token.encode()).hexdigest()})
    return token


@contextmanager
def api_server(engine, url, bundle, *, conflict=False):
    master_token = token_urlsafe(32)
    master = create_actor(engine, "MASTER", master_token)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "SHIFTLENS_GROQ_ADMISSION", "CORS_ALLOWED_ORIGINS", "VITE_API_BASE_URL"):
        env.pop(key, None)
    env.update(
        DATABASE_URL=url.render_as_string(hide_password=False),
        PUBLIC_BUNDLE_SHA256=bundle.bundle_sha256,
    )
    launch = ([sys.executable, str(Path(__file__).resolve()), "--serve-conflict", str(port)] if conflict
              else [sys.executable, "-m", "uvicorn", "backend.app.main:app",
                    "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"])
    with subprocess.Popen(
        launch, cwd=ROOT, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as server:
        try:
            wait_ready(address, server)
            yield address, master, master_token
        finally:
            if server.poll() is None:
                server.terminate()
            server.wait(timeout=10)


def run_browser(engine, url, seed, bundle, conflict_engine, conflict_url, synthetic, screenshot_dir):
    npm = which("npm.cmd") or which("npm")
    if not npm:
        raise RuntimeError("npm must be available")
    with (api_server(engine, url, bundle) as (address, master, master_token),
          api_server(conflict_engine, conflict_url, synthetic, conflict=True) as (conflict_address, _, conflict_token),
          TemporaryDirectory() as regression_screenshots):
        env = {**os.environ, "SHIFTLENS_API_TARGET": address, "SHIFTLENS_MASTER_TOKEN": master_token,
               "SHIFTLENS_EXPIRED_MASTER_TOKEN": expired_token(engine, master),
               "SHIFTLENS_CONFLICT_API_TARGET": conflict_address, "SHIFTLENS_CONFLICT_MASTER_TOKEN": conflict_token,
               "SHIFTLENS_PHASE4_SCREENSHOTS_DIR": str(screenshot_dir),
               "SHIFTLENS_CONFLICT_SCREENSHOTS_DIR": str(screenshot_dir),
               "SHIFTLENS_SCREENSHOTS_DIR": regression_screenshots}
        for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "SHIFTLENS_GROQ_ADMISSION", "VITE_API_BASE_URL"):
            env.pop(key, None)
        subprocess.run([npm, "run", "test:e2e"], cwd=ROOT / "frontend", env=env, check=True)
    with engine.connect() as connection:
        decisions = list(connection.execute(text(
            "SELECT d.version,d.category FROM stop_decisions d JOIN stop_events e ON d.event_id=e.id "
            "JOIN state_intervals s ON e.state_interval_id=s.id "
            "WHERE e.shift_id=:shift AND s.end_at-s.start_at=interval '30 minutes' ORDER BY d.version"
        ), {"shift": seed["shift_id"]}))
        if [tuple(row) for row in decisions] != [(1, "OTHER"), (2, "OTHER"), (3, "BREAKDOWN")]:
            raise RuntimeError("Decision history was not captured in PostgreSQL")
        original_bytes = dict(connection.execute(text(
            "SELECT filename,content FROM source_files WHERE import_id=:id"
        ), {"id": seed["import_id"]}).all())
        if original_bytes != {name: source.content for name, source in bundle.source_files.items()}:
            raise RuntimeError("The original source bundle changed")
    result = persistence.read_shift(engine, seed["shift_id"], {"id": master, "roles": ["MASTER", "MAINTAINER"]})
    production = result["production"]
    if (result["metrics"]["oee_percent"] != "76.00" or result["time"]["stop_seconds"] != 3000
            or result["downtime_by_reason"]["breakdown_seconds"] != 1800
            or (production["target_good"], production["good"], production["shortfall"]) != (1500, 1368, 132)):
        raise RuntimeError("PostgreSQL read-back did not preserve the shift metrics and updated reason")
    print("PostgreSQL verified: decisions v1/v2 OTHER, v3 BREAKDOWN; 30 min transferred; "
          "total STOP 50 min, OEE 76%, target 1500, good 1368, shortfall 132; seven original CSVs unchanged.")


@contextmanager
def isolated_schema(server, url, prefix):
    schema = f"{prefix}_{uuid4().hex}"
    isolated_url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(isolated_url, hide_parameters=True)
    with server.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    try:
        config = Config(str(ROOT / "alembic.ini"))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        yield engine, isolated_url
    finally:
        engine.dispose()
        with server.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--serve-conflict", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve_conflict is not None:
        serve_conflict(args.serve_conflict)
        return
    if args.screenshots is None:
        parser.error("Set --screenshots before starting.")
    address = os.environ.get("POSTGRES_TEST_URL")
    csv_dir = os.environ.get("S01_CSV_DIR")
    if not address or not csv_dir:
        parser.error("Set POSTGRES_TEST_URL and S01_CSV_DIR before starting.")
    url = make_url(address)
    if url.get_backend_name() != "postgresql" or url.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error("Use a local PostgreSQL database.")

    bundle = load_shift(Path(csv_dir))
    if (bundle.shift.machine_id, bundle.shift.shift_id) != ("TPA-01", "S01"):
        parser.error("Use the permitted participant S01 bundle.")
    synthetic = conflict_bundle()
    server = create_engine(url, hide_parameters=True)
    try:
        with (isolated_schema(server, url, "phase4") as (engine, isolated_url),
              isolated_schema(server, url, "phase4_conflict") as (conflict_engine, conflict_url)):
            seed, _ = persistence.store_import(engine, bundle, create_actor(engine, "MAINTAINER"))
            persistence.store_import(conflict_engine, synthetic, create_actor(conflict_engine, "MAINTAINER"))
            run_browser(engine, isolated_url, seed, bundle, conflict_engine, conflict_url,
                        synthetic, args.screenshots.resolve())
    finally:
        server.dispose()


if __name__ == "__main__":
    main()
