import csv
from decimal import Decimal
import hashlib
import os
from pathlib import Path

import pytest


TIME = "2026-01-01T08:"


def timestamp(minute):
    return TIME + f"{minute:02}:00+05:00"


@pytest.fixture
def tables(tmp_path):
    layout = {
        "shifts": (("product", "start", "end", "planned_seconds", "ideal_cycle_s", "active_cavities", "target_good"), [
            ("part", timestamp(0), timestamp(55), 2700, "30.5", 2, 10),
        ]),
        "states": (("record_id", "start", "end", "state"), [
            ("R1", timestamp(0), timestamp(10), "RUN"),
            ("D1", timestamp(10), timestamp(20), "STOP"),
            ("R2", timestamp(20), timestamp(30), "RUN"),
            ("B1", timestamp(30), timestamp(40), "BREAK"),
            ("R3", timestamp(40), timestamp(50), "RUN"),
            ("D2", timestamp(50), timestamp(55), "STOP"),
        ]),
        "planned_breaks": (("start", "end"), [(timestamp(30), timestamp(40))]),
        "cycles": (("cycle_no", "end", "duration_s", "produced"), [
            (1, timestamp(10), 30, 2), (2, timestamp(25), 30, 2),
        ]),
        "quality": (("scope", "produced", "rejected"), [("whole_shift", 4, 1)]),
        "messages": (("record_id", "time", "message"), [
            ("A1", timestamp(10), "Message at STOP start"),
            ("A2", timestamp(20), "Message at STOP end"),
        ]),
        "notes": (("record_id", "start", "end", "comment"), [
            ("N1", timestamp(15), timestamp(52), "One note about two stops"),
            ("N2", timestamp(20), timestamp(30), "Touches only the boundary"),
        ]),
    }
    for filename, (columns, rows) in layout.items():
        with (tmp_path / f"{filename}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(("machine_id", "shift_id", *columns))
            writer.writerows(("machine-x", "shift-x", *row) for row in rows)
    return tmp_path


def mutate(directory, filename, row, field, value):
    path = directory / filename
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames
        rows = list(reader)
    rows[row][field] = value
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, header)
        writer.writeheader()
        writer.writerows(rows)


def test_preserves_original_bytes_timestamps_and_keys(tables):
    from backend.app.imports import load_shift

    bundle = load_shift(tables)
    assert bundle.shift.machine_id == "machine-x"
    assert bundle.shift.shift_id == "shift-x"
    assert bundle.shift.ideal_cycle_s == Decimal("30.5")
    assert bundle.shift.start.isoformat() == timestamp(0)
    assert bundle.shift.source.values["start"] == timestamp(0)
    assert bundle.shift.source.row == 2
    assert bundle.states[1].record_id == "D1"
    assert bundle.states[1].kind == "STOP"
    assert bundle.quality.produced == 4
    assert bundle.source_files["states.csv"].content == (tables / "states.csv").read_bytes()
    expected_lines = "".join(
        f"{source.name}:{hashlib.sha256(source.read_bytes()).hexdigest()}\n"
        for source in sorted(tables.glob("*.csv"))
    )
    assert bundle.bundle_sha256 == hashlib.sha256(expected_lines.encode()).hexdigest()


def test_half_open_stops_and_partial_note_overlap(tables):
    from backend.app.imports import load_shift

    bundle = load_shift(tables)
    assert [item.state.record_id for item in bundle.stop_matches] == ["D1", "D2"]
    assert [[(link.record_id, link.matched_stop_count) for link in item.evidence] for item in bundle.stop_matches] == [
        [("A1", 1), ("N1", 2)], [("N1", 2)],
    ]
    assert [source.record_id for source in bundle.messages] == ["A1", "A2"]
    assert [source.record_id for source in bundle.notes] == ["N1", "N2"]


@pytest.mark.parametrize(("filename", "row", "field", "replacement", "code"), [
    ("cycles.csv", 1, "cycle_no", "1", "DUPLICATE_ID"),
    ("notes.csv", 1, "record_id", "A1", "DUPLICATE_ID"),
    ("states.csv", 1, "start", timestamp(9), "OVERLAPPING_STATES"),
    ("states.csv", 1, "start", timestamp(11), "STATE_GAP"),
    ("states.csv", 1, "end", timestamp(9), "INVALID_INTERVAL"),
    ("states.csv", 1, "state", "NO_SIGNAL", "INVALID_VALUE"),
    ("notes.csv", 1, "end", timestamp(20), "INVALID_INTERVAL"),
    ("cycles.csv", 1, "end", timestamp(15), "CYCLE_OUTSIDE_RUN"),
    ("cycles.csv", 1, "end", timestamp(20), "CYCLE_OUTSIDE_RUN"),
    ("quality.csv", 0, "produced", "5", "PRODUCTION_MISMATCH"),
    ("quality.csv", 0, "rejected", "5", "INVALID_QUALITY_COUNTS"),
    ("shifts.csv", 0, "planned_seconds", "3000", "PLANNED_SECONDS_MISMATCH"),
    ("shifts.csv", 0, "planned_seconds", "9223372036854775807", "PLANNED_SECONDS_MISMATCH"),
    ("planned_breaks.csv", 0, "start", timestamp(31), "BREAK_MISMATCH"),
    ("cycles.csv", 0, "duration_s", "3.5", "INVALID_INTEGER"),
    ("cycles.csv", 0, "machine_id", "wrong", "SHIFT_MISMATCH"),
    ("messages.csv", 0, "message", "", "REQUIRED_FIELD"),
    ("messages.csv", 0, "message", "invalid\x00text", "INVALID_VALUE"),
    ("messages.csv", 0, "time", "2026-01-01T08:10:00", "INVALID_TIMESTAMP"),
    ("messages.csv", 0, "time", timestamp(55), "TIMESTAMP_OUTSIDE_SHIFT"),
])
def test_invalid_bundle_reports_structured_issue(tables, filename, row, field, replacement, code):
    from backend.app.imports import ImportValidationError, load_shift

    mutate(tables, filename, row, field, replacement)
    with pytest.raises(ImportValidationError) as caught:
        load_shift(tables)
    issue, = caught.value.issues
    assert (issue.file, issue.row, issue.field, issue.code) == (filename, row + 2, field, code)


@pytest.mark.parametrize(("contents", "code"), [
    (None, "MISSING_FILE"),
    (b"unrecognized,columns\nvalue,not-schema\n", "INVALID_HEADER"),
    (b"\xff", "INVALID_ENCODING"),
    (b"machine_id,shift_id,record_id,time,message\nshort,field\n", "INVALID_ROW"),
    (b'machine_id,shift_id,record_id,time,message\n"unclosed', "INVALID_CSV"),
])
def test_missing_or_malformed_file(tables, contents, code):
    from backend.app.imports import ImportValidationError, load_shift

    source = tables / "messages.csv"
    if contents is None:
        source.unlink()
    else:
        source.write_bytes(contents)
    with pytest.raises(ImportValidationError) as caught:
        load_shift(tables)
    issue, = caught.value.issues
    assert (issue.file, issue.code) == ("messages.csv", code)


def test_supported_participant_s01():
    from backend.app.imports import load_shift

    data = os.environ.get("S01_CSV_DIR")
    if not data:
        pytest.skip("Set S01_CSV_DIR to the authorized basic/S01 folder")
    bundle = load_shift(Path(data))
    assert (bundle.shift.shift_id, bundle.shift.machine_id) == ("S01", "TPA-01")
    assert len(bundle.source_files) == 7
    assert (bundle.quality.produced, bundle.quality.rejected) == (1440, 72)
    assert [stop.state.record_id for stop in bundle.stop_matches] == ["S01-D0", "S01-D2"]
