import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path

import pytest


def test_series_require_contiguous_time_numbers_and_the_same_run():
    from backend.app.oee.slow_cycles import find_slow_cycles

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def at(seconds):
        return start + timedelta(seconds=seconds)

    cycles = [(number, at(end), duration) for number, end, duration in (
        (1, 12, 12), (2, 24, 12), (3, 34, 10), (5, 46, 12), (7, 58, 12),
        (8, 70, 12), (9, 82, 12), (10, 94, 12), (11, 106, 12),
        (12, 118, 12), (13, 131, 12), (14, 143, 12),
    )]
    runs = [(at(0), at(58)), (at(58), at(90)), (at(100), at(143))]
    series = find_slow_cycles(reversed(cycles), reversed(runs), ideal_cycle_s=Decimal("10"), active_cavities=2)
    assert [(item.first_cycle_no, item.last_cycle_no, item.start, item.end) for item in series] == [
        (first, last, at(begin), at(end)) for first, last, begin, end in (
            (1, 2, 0, 24), (5, 5, 34, 46), (7, 7, 46, 58), (8, 9, 58, 82), (12, 12, 106, 118),
            (13, 14, 119, 143),
        )
    ]
    assert series[0].to_api() == {
        "start_at": "2026-01-01T00:00:00+00:00", "end_at": "2026-01-01T00:00:24+00:00",
        "first_cycle_no": 1, "last_cycle_no": 2, "cycle_count": 2, "ideal_cycle_s": "10",
        "max_duration_s": 12, "duration_counts": {"12": 2}, "excess_seconds": "4.00",
        "equivalent_parts": "0.80",
    }
    assert find_slow_cycles(cycles, runs, ideal_cycle_s=Decimal("12"), active_cavities=2) == ()


def test_fractional_norm_rounds_only_in_the_response():
    from backend.app.oee.slow_cycles import find_slow_cycles

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    split = start + timedelta(seconds=12)
    end = split + timedelta(seconds=13)
    result, = find_slow_cycles([(9, split, 12), (10, end, 13)], [(start, end)],
                               ideal_cycle_s=Decimal("11.5"), active_cavities=4)
    assert result.to_api()["excess_seconds"] == "2.00"
    assert result.to_api()["equivalent_parts"] == "0.70"


# Reference windows established by the independent analysis in docs/OEE-AUDIT.md.
EXPECTED_WINDOWS = {
    "S01": "08:43:30/09:23:30/60 10:52:00/11:32:00/60 12:59:00/13:39:00/60 14:59:00/15:39:00/60",
    "S02": "08:54:24/09:23:12/54 10:10:48/10:47:36/69 12:33:12/13:18:00/84 14:49:12/15:42:00/99",
    "S03": "08:35:30/09:13:30/57 10:14:30/11:00:30/69 12:15:00/13:09:00/81 15:23:00/15:45:00/33",
    "S04": "08:09:12/08:54:00/84 10:12:00/11:04:48/99 13:03:36/13:22:48/36 14:32:24/15:07:36/66",
    "S05": "08:26:30/09:20:30/81 11:00:30/11:20:30/30 12:28:30/12:56:30/42 14:51:30/15:23:30/48",
    "S06": "08:27:36/08:46:48/36 10:53:36/11:22:24/54 12:36:24/13:13:12/69 14:12:36/15:04:24/97",
    "S07": "08:38:00/09:06:00/42 11:03:00/11:41:00/57 13:04:00/13:50:00/69 14:29:00/15:25:00/84",
    "S08": "08:07:12/08:44:00/69 10:27:12/11:12:00/84 12:26:24/13:19:12/99 14:50:48/15:13:12/42",
    "S09": "08:47:00/09:33:00/69 10:30:30/11:24:30/81 12:31:30/12:51:30/30 14:48:00/15:18:00/45",
    "S10": "08:37:36/09:30:24/99 10:03:12/10:22:24/36 14:36:24/15:18:00/78",
}


def read_rows(directory, name):
    with (directory / f"{name}.csv").open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_matches_all_39_independently_audited_windows_from_participant_csvs():
    from backend.app.oee.slow_cycles import find_slow_cycles

    paths = [os.environ.get(name) for name in ("S01_CSV_DIR", "HISTORY_CSV_DIR")]
    if not all(paths):
        pytest.skip("Set S01_CSV_DIR and HISTORY_CSV_DIR to participant CSV directories")

    by_shift = {}
    for directory in map(Path, paths):
        states = read_rows(directory, "states")
        cycle_rows = read_rows(directory, "cycles")
        for shift in read_rows(directory, "shifts"):
            machine, source_id = shift["machine_id"], shift["shift_id"]

            def same_shift(row):
                return (row["machine_id"], row["shift_id"]) == (machine, source_id)

            cycles = [(int(row["cycle_no"]), datetime.fromisoformat(row["end"]), int(row["duration_s"]))
                      for row in cycle_rows if same_shift(row)]
            runs = [(datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"]))
                    for row in states if same_shift(row) and row["state"] == "RUN"]
            result = find_slow_cycles(cycles, runs, ideal_cycle_s=Decimal(shift["ideal_cycle_s"]),
                                      active_cavities=int(shift["active_cavities"]))
            by_shift[source_id] = [f"{item.start:%H:%M:%S}/{item.end:%H:%M:%S}/{item.cycle_count}" for item in result]
            if source_id == "S06":
                long_series = result[-1]
                longest = [(number, end, duration) for number, end, duration in cycles if duration == 33]
                assert [number for number, _, _ in longest] == [722, 723, 724, 725]
                assert long_series.start == longest[0][1] - timedelta(seconds=33)
                assert longest[0][1] - timedelta(seconds=33) == datetime.fromisoformat("2026-11-03T14:12:36+05:00")
                assert longest[-1][1] == datetime.fromisoformat("2026-11-03T14:14:48+05:00") < long_series.end
                assert long_series.to_api()["duration_counts"] == {"32": 93, "33": 4}

    assert by_shift == {shift: windows.split() for shift, windows in EXPECTED_WINDOWS.items()}
    assert sum(map(len, by_shift.values())) == 39
