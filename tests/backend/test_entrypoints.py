import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient


def test_health_reports_process_and_readiness_requires_database():
    from backend.app.main import app

    with TestClient(app) as client:
        live = client.get("/healthz")
        assert live.status_code == 200
        assert live.json() == {"status": "ok"}
        ready = client.get("/readyz")
        assert ready.status_code == 503
        assert ready.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_local_cli_reports_structured_errors_for_missing_csv(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "backend.app", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 2 and not result.stdout
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "IMPORT_VALIDATION_FAILED"
    issue = error["details"]["issues"][0]
    assert set(issue) >= {"file", "row", "field", "code"}


def test_local_cli_computes_s01_from_participant_files():
    source = os.environ.get("S01_CSV_DIR")
    if not source:
        pytest.skip("Set S01_CSV_DIR to the participant basic/S01 directory")
    result = subprocess.run(
        [sys.executable, "-m", "backend.app", str(Path(source))],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["metrics"]["oee_percent"] == "76.00"
    assert data["production"]["good"] == 1368
    assert data["production"]["shortfall"] == 132
    assert data["time"]["stop_seconds"] == 3000
