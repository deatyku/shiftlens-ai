from pathlib import Path
import subprocess
import sys

LAUNCHER = Path(__file__).resolve().parents[2] / "scripts" / "windows" / "recovery_launcher.py"


def test_recovery_launcher_preserves_exit_and_never_logs_exception_text(tmp_path):
    target = tmp_path / "synthetic.py"
    log = tmp_path / "recovery.log"
    target.write_text("raise RuntimeError('DO-NOT-LOG-synthetic-secret')", encoding="utf-8")
    result = subprocess.run([sys.executable, str(LAUNCHER), "--log", str(log), str(target)],
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert "START pid=" in log.read_text(encoding="utf-8")
    contents = log.read_text(encoding="utf-8")
    assert "END pid=" in contents and "RuntimeError" in contents and "exit=1" in contents
    assert "DO-NOT-LOG" not in contents + result.stdout + result.stderr


def test_recovery_launcher_runs_in_process_and_rotates(tmp_path):
    target = tmp_path / "synthetic.py"
    target.write_text("import sys\nassert sys.argv[1:] == ['qa arg']\nsys.exit(7)", encoding="utf-8")
    log = tmp_path / "recovery.log"
    log.write_text("x" * (128 * 1024), encoding="utf-8")
    result = subprocess.run([sys.executable, str(LAUNCHER), "--log", str(log), str(target), "qa arg"],
                            capture_output=True, text=True)
    assert result.returncode == 7
    assert (tmp_path / "recovery.log.1").is_file()
    assert "exit=7" in log.read_text(encoding="utf-8")
