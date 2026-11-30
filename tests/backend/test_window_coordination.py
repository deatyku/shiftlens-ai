from pathlib import Path
import os
import subprocess
import sys
import time

import pytest

LAUNCHER = Path(__file__).resolve().parents[2] / "scripts" / "windows" / "recovery_launcher.py"


@pytest.mark.skipif(os.name != "nt", reason="Windows file locks and Task Scheduler")
def test_operator_lease_survives_other_launches_and_releases_after_termination(tmp_path):
    marker = tmp_path / "started"
    app = tmp_path / "target.py"
    app.write_text("from pathlib import Path\nimport sys, time\nPath(sys.argv[1]).touch()\ntime.sleep(30)", encoding="utf-8")
    base = [sys.executable, str(LAUNCHER), "--log", str(tmp_path / "run.log"),
            "--coordination-root", str(tmp_path)]
    operator = subprocess.Popen([*base, "--operator", str(app), str(marker)])
    try:
        until = time.monotonic() + 5
        while not marker.exists() and operator.poll() is None and time.monotonic() < until:
            time.sleep(.02)
        assert marker.exists()
        marker.unlink()
        other = subprocess.run([*base, str(app), str(marker)], timeout=3)
        assert other.returncode == 0 and not marker.exists()
    finally:
        operator.kill()
        operator.wait(timeout=5)
    recovery = subprocess.Popen([*base, str(app), str(marker)])
    try:
        until = time.monotonic() + 5
        while not marker.exists() and recovery.poll() is None and time.monotonic() < until:
            time.sleep(.02)
        assert marker.exists()
    finally:
        recovery.kill()
        recovery.wait(timeout=5)
