from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import sys

import pytest
from sqlalchemy import text

from backend.app import persistence
from backend.app.imports import ImportValidationError
from test_http_import import db


@pytest.fixture
def advanced_files():
    directory = os.environ.get("HISTORY_CSV_DIR")
    if not directory:
        pytest.skip("HISTORY_CSV_DIR is required for participant history integration")
    return {item.name: item.read_bytes() for item in Path(directory).glob("*.csv")}


def read_rows(content):
    return list(csv.DictReader(StringIO(content.decode("utf-8-sig"), newline="")))


def test_history_validates_all_nine_shifts_and_separates_originals(advanced_files):
    from backend.app.imports import load_history_files

    history = load_history_files(advanced_files)
    assert len(history.shifts) == 9
    assert {item.shift.shift_id for item in history.shifts} == {f"S{i:02}" for i in range(2, 11)}
    assert {name: original.content for name, original in history.original_files.items()} == advanced_files
    assert all(original.sha256 == sha256(original.content).hexdigest() for original in history.original_files.values())
    for shift in history.shifts:
        identity = (shift.shift.machine_id, shift.shift.shift_id)
        for name, projection in shift.source_files.items():
            assert projection.sha256 == sha256(projection.content).hexdigest()
            assert projection.content != advanced_files[name]
            assert all((row["machine_id"], row["shift_id"]) == identity for row in read_rows(projection.content))
    s10 = next(item for item in history.shifts if item.shift.shift_id == "S10")
    assert s10.quality.scope == "observed_cycles_only"
    assert sum((item.end - item.start).total_seconds() for item in s10.states if item.kind == "NO_SIGNAL") == 6000


@pytest.mark.parametrize(("filename", "old", "new", "code", "field"), [
    ("cycles.csv", b"TPA-02,S02,1,", b"TPA-02,orphan,1,", "SHIFT_MISMATCH", "shift_id"),
    ("quality.csv", b"observed_cycles_only", b"whole_shift", "QUALITY_SCOPE_MISMATCH", "scope"),
    ("states.csv", b"12:08:00+05:00,2026-11-05T13:48", b"12:08:01+05:00,2026-11-05T13:48", "STATE_GAP", "start"),
    ("shifts.csv", b"2026-11-01T08:00:00+05:00", b"2026-11-01T03:00:00Z", "INVALID_UTC_OFFSET", "start"),
])
def test_history_validation_reports_original_csv_row(advanced_files, filename, old, new, code, field):
    from backend.app.imports import load_history_files

    assert old in advanced_files[filename]
    advanced_files[filename] = advanced_files[filename].replace(old, new, 1)
    lines = advanced_files[filename].splitlines()
    source_row = next(index for index, line in enumerate(lines, 1) if new in line and old not in line)
    if code == "QUALITY_SCOPE_MISMATCH":
        source_row = next(index for index, line in enumerate(lines, 1) if b",S10," in line)
    with pytest.raises(ImportValidationError) as error:
        load_history_files(advanced_files)
    issue, = error.value.issues
    assert (issue.file, issue.row, issue.field, issue.code) == (filename, source_row, field, code)


def test_history_import_concurrent_repeat_preserves_files_and_ids(db, advanced_files):
    from backend.app.imports import load_history_files

    history = load_history_files(advanced_files)
    actor = persistence.lookup_actor(db, "local-test-maintainer")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: persistence.store_history_import(db, history, actor["id"]), range(2)))
    assert sorted(created for _, created in results) == [False, True]
    first, second = (payload for payload, _ in results)
    assert first["batch_id"] == second["batch_id"]
    assert first["bundle_sha256"] == second["bundle_sha256"] == history.bundle_sha256
    assert {row["shift_id"] for row in first["shifts"]} == {row["shift_id"] for row in second["shifts"]}
    with db.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM history_import_batches")) == 1
        assert conn.scalar(text("SELECT count(*) FROM history_import_shifts")) == 9
        assert conn.scalar(text("SELECT count(*) FROM shifts")) == 9
        assert conn.scalar(text("SELECT count(*) FROM source_files WHERE source_kind = 'SHIFT_PROJECTION'")) == 63
        originals = conn.execute(text("SELECT filename,sha256,content FROM history_import_files")).all()
    assert {row.filename: (row.sha256, row.content) for row in originals} == {
        name: (sha256(content).hexdigest(), content) for name, content in advanced_files.items()
    }


def test_history_conflict_rolls_back_fresh_shifts_and_batch(db, advanced_files):
    from backend.app.imports import load_history_files

    actor = persistence.lookup_actor(db, "local-test-maintainer")
    files_s10 = {
        name: b"\n".join([content.splitlines()[0], *[line for line in content.splitlines()[1:] if b",S10," in line]]) + b"\n"
        for name, content in advanced_files.items()
    }
    old, _ = persistence.store_history_import(db, load_history_files(files_s10), actor["id"])
    advanced_files["shifts.csv"] = advanced_files["shifts.csv"].replace(b"27000,24,4,3650", b"27000,24,4,3660")
    with pytest.raises(persistence.ImportConflict):
        persistence.store_history_import(db, load_history_files(advanced_files), actor["id"])
    with db.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM history_import_batches")) == 1
        assert conn.scalar(text("SELECT count(*) FROM history_import_files")) == 7
        assert conn.scalar(text("SELECT count(*) FROM history_import_shifts")) == 1
        assert conn.scalar(text("SELECT count(*) FROM imports")) == 1
        assert conn.scalar(text("SELECT id::text FROM shifts")) == old["shifts"][0]["shift_id"]


def test_history_cli_requires_active_maintainer_and_writes_only_after_validation(db, monkeypatch, capsys, advanced_files, tmp_path):
    from backend.app.local_admin import main

    for name, content in advanced_files.items():
        (tmp_path / name).write_bytes(content)
    monkeypatch.setattr(sys, "argv", ["local_admin", "import-history", str(tmp_path)])
    monkeypatch.setenv("SHIFTLENS_HISTORY_MAINTAINER_TOKEN", "local-test-master")
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    assert "local-test-master" not in capsys.readouterr().err
    monkeypatch.setenv("SHIFTLENS_HISTORY_MAINTAINER_TOKEN", "local-test-maintainer")
    (tmp_path / "quality.csv").write_bytes(advanced_files["quality.csv"].replace(b"observed_cycles_only", b"whole_shift"))
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    assert "QUALITY_SCOPE_MISMATCH" in capsys.readouterr().err
    with db.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM history_import_batches")) == 0
    (tmp_path / "quality.csv").write_bytes(advanced_files["quality.csv"])
    main()
    output = capsys.readouterr().out
    assert "local-test-maintainer" not in output
    assert len(json.loads(output)["shifts"]) == 9
