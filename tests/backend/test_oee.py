import csv
import os
import shutil
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest


def bundle(*, run=400, stop=100, pause=100, unknown=0, ideal="10", cavities=2, produced=64,
           rejected=4, target_good=70):
    start = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=5)))
    current = start
    states = []
    for kind, duration in (("RUN", run), ("STOP", stop), ("BREAK", pause), ("NO_SIGNAL", unknown)):
        if duration:
            end = current + timedelta(seconds=duration)
            states.append(SimpleNamespace(kind=kind, start=current, end=end))
            current = end
    shift = SimpleNamespace(
        start=start,
        end=current,
        planned_seconds=run + stop + unknown,
        ideal_cycle_s=Decimal(ideal),
        active_cavities=cavities,
        target_good=target_good,
    )
    quality = SimpleNamespace(produced=produced, rejected=rejected,
                              scope="observed_cycles_only" if unknown else "whole_shift")
    return SimpleNamespace(shift=shift, states=states, quality=quality)


def test_exact_metrics_and_loss_balance():
    from backend.app.oee import calculate_oee

    result = calculate_oee(bundle())
    api = result.to_api()
    assert result.oee == result.direct_oee == Fraction(3, 5)
    assert api["metrics"] == {
        "scope": "WHOLE_SHIFT",
        "availability_percent": "80.00",
        "performance_percent": "80.00",
        "quality_percent": "93.75",
        "oee_percent": "60.00",
        "full_shift_oee_percent": "60.00",
    }
    assert api["production"] == {
        "target_good": 70,
        "produced": 64,
        "good": 60,
        "rejected": 4,
        "shortfall": 10,
        "plan_completion_percent": "85.71",
        "plan_delta": -10,
        "quality_scope": "whole_shift",
    }
    assert api["losses"] == {
        "theoretical_parts": "100.00",
        "availability_parts": "20.00",
        "performance_parts": "16.00",
        "quality_parts": "4.00",
        "unknown_capacity_parts": "0.00",
        "total_gap_from_theoretical_parts": "40.00",
    }
    assert api["time"]["stop_seconds"] == 100
    assert api["time"]["shift_seconds"] == 600
    assert api["time"]["planned_seconds"] == 500
    assert api["coverage_percent"] == "100.00"
    assert api["warnings"] == []


@pytest.mark.parametrize(
    ("source", "performance", "oee", "speed_loss", "warning"),
    [
        (bundle(ideal="8"), "64.00", "48.00", "36.00", []),
        (bundle(cavities=4), "40.00", "30.00", "96.00", []),
        (bundle(produced=84, rejected=4), "105.00", "80.00", "-4.00", ["PERFORMANCE_OVER_100"]),
    ],
)
def test_changed_norm_or_output_changes_metrics(source, performance, oee, speed_loss, warning):
    from backend.app.oee import calculate_oee

    result = calculate_oee(source)
    api = result.to_api()
    assert api["metrics"]["performance_percent"] == performance
    assert api["metrics"]["oee_percent"] == oee
    assert api["losses"]["performance_parts"] == speed_loss
    assert api["warnings"] == warning
    assert result.oee == result.direct_oee
    losses = api["losses"]
    assert sum(Decimal(losses[name]) for name in (
        "availability_parts", "performance_parts", "quality_parts",
    )) == Decimal(losses["total_gap_from_theoretical_parts"])
    if source.quality.produced > source.shift.target_good:
        assert api["production"]["shortfall"] == 0
        assert api["production"]["plan_delta"] == 10


@pytest.mark.parametrize(
    ("source", "availability", "performance", "coverage", "oee"),
    [
        (bundle(run=0, produced=0, rejected=0), "0.00", None, "100.00", "0.00"),
        (bundle(produced=0, rejected=0), "80.00", "0.00", "100.00", "0.00"),
        (bundle(run=0, stop=0, produced=0, rejected=0), None, None, None, None),
    ],
)
def test_zero_denominators_are_explicit(source, availability, performance, coverage, oee):
    from backend.app.oee import calculate_oee

    result = calculate_oee(source)
    api = result.to_api()
    assert api["metrics"]["availability_percent"] == availability
    assert api["metrics"]["performance_percent"] == performance
    assert api["metrics"]["quality_percent"] is None
    assert api["metrics"]["oee_percent"] == oee
    assert api["coverage_percent"] == coverage
    assert len(api["warnings"]) > 0
    assert result.oee == result.direct_oee


def test_partial_shift_uses_observed_window_and_hides_full_shift_plan_results():
    from backend.app.oee import calculate_oee

    result = calculate_oee(bundle(run=18720, stop=2280, pause=1800, unknown=6000, ideal="24", cavities=4,
                                  produced=2836, rejected=79, target_good=3650))
    api = result.to_api(historical=True)
    assert result.oee == result.direct_oee == Fraction(2757 * 6, 21000)
    assert api["coverage_percent"] == "77.78"
    assert api["time"] == {
        "shift_seconds": 28800, "observed_seconds": 21000, "planned_seconds": 27000, "run_seconds": 18720,
        "stop_seconds": 2280, "break_seconds": 1800, "unknown_seconds": 6000,
    }
    assert api["metrics"] == {
        "scope": "OBSERVED_WINDOW", "availability_percent": "89.14", "performance_percent": "90.90",
        "quality_percent": "97.21", "oee_percent": "78.77", "full_shift_oee_percent": None,
    }
    assert api["production"] == {
        "target_good": 3650, "produced": 2836, "good": 2757, "rejected": 79,
        "shortfall": None, "plan_completion_percent": None, "plan_delta": None,
        "quality_scope": "observed_cycles_only", "reject_rate_percent": "2.79",
    }
    assert api["losses"] == {
        "theoretical_parts": "4500.00", "availability_parts": "380.00", "performance_parts": "284.00",
        "performance_seconds": "1704.00", "quality_parts": "79.00", "unknown_capacity_parts": "1000.00",
        "total_gap_from_theoretical_parts": "1743.00",
    }


def test_full_loss_of_signal_differs_from_confirmed_zero_production():
    from backend.app.oee import calculate_oee

    lost = calculate_oee(bundle(run=0, stop=0, unknown=100, produced=0, rejected=0)).to_api(historical=True)
    stopped = calculate_oee(bundle(run=0, stop=100, produced=0, rejected=0)).to_api(historical=True)
    assert lost["coverage_percent"] == "0.00"
    assert lost["metrics"]["scope"] == "OBSERVED_WINDOW"
    assert all(value is None for name, value in lost["metrics"].items() if name != "scope")
    assert lost["time"]["stop_seconds"] == lost["time"]["observed_seconds"] == 0
    assert lost["production"]["shortfall"] is None
    assert lost["production"]["reject_rate_percent"] is None
    assert lost["losses"]["unknown_capacity_parts"] == "20.00"
    assert stopped["coverage_percent"] == "100.00"
    assert stopped["time"]["stop_seconds"] == 100
    assert stopped["metrics"]["oee_percent"] == "0.00"
    assert stopped["production"]["shortfall"] == 70


@pytest.fixture
def source_csv_dir():
    source = os.environ.get("S01_CSV_DIR")
    if not source:
        pytest.skip("Set S01_CSV_DIR to the authorized participants' seven CSV files")
    return Path(source)


def test_approved_s01_oee(source_csv_dir):
    from backend.app.imports import load_shift
    from backend.app.oee import calculate_oee

    result = calculate_oee(load_shift(source_csv_dir))
    api = result.to_api()
    assert result.oee == result.direct_oee == Fraction(19, 25)
    assert api["time"] == {
        "shift_seconds": 28800,
        "planned_seconds": 27000,
        "run_seconds": 24000,
        "stop_seconds": 3000,
        "break_seconds": 1800,
        "unknown_seconds": 0,
        "observed_seconds": 27000,
    }
    assert api["metrics"] == {
        "scope": "WHOLE_SHIFT",
        "availability_percent": "88.89",
        "performance_percent": "90.00",
        "quality_percent": "95.00",
        "oee_percent": "76.00",
        "full_shift_oee_percent": "76.00",
    }
    assert api["production"] == {
        "target_good": 1500,
        "produced": 1440,
        "good": 1368,
        "rejected": 72,
        "shortfall": 132,
        "plan_completion_percent": "91.20",
        "plan_delta": -132,
        "quality_scope": "whole_shift",
    }
    assert api["losses"] == {
        "theoretical_parts": "1800.00",
        "availability_parts": "200.00",
        "performance_parts": "160.00",
        "quality_parts": "72.00",
        "unknown_capacity_parts": "0.00",
        "total_gap_from_theoretical_parts": "432.00",
    }


@pytest.mark.parametrize("change", ["cycle_standard", "output", "extra_evidence"])
def test_oee_changes_when_approved_csv_values_change(source_csv_dir, tmp_path, change):
    from backend.app.imports import load_shift
    from backend.app.oee import calculate_oee

    for name in ("shifts", "states", "cycles", "messages", "notes", "quality", "planned_breaks"):
        shutil.copyfile(source_csv_dir / f"{name}.csv", tmp_path / f"{name}.csv")

    def change_first_row(filename, field, value, *, append=False):
        path = tmp_path / filename
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            columns = reader.fieldnames
            rows = list(reader)
        if append:
            rows.append({**rows[0], field: value})
        else:
            rows[0][field] = value
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)

    if change == "cycle_standard":
        change_first_row("shifts.csv", "ideal_cycle_s", "34")
        result = calculate_oee(load_shift(tmp_path))
        api = result.to_api()
        assert result.oee == result.direct_oee == Fraction(1368 * 17, 27000)
        assert api["metrics"]["performance_percent"] == "102.00"
        assert api["losses"]["performance_parts"] == "-28.24"
        assert api["warnings"] == ["PERFORMANCE_OVER_100"]
    elif change == "output":
        change_first_row("cycles.csv", "produced", "1")
        change_first_row("quality.csv", "produced", "1439")
        result = calculate_oee(load_shift(tmp_path))
        api = result.to_api()
        assert result.oee == result.direct_oee == Fraction(1367, 1800)
        assert api["production"]["good"] == 1367
        assert api["production"]["shortfall"] == 133
        assert api["losses"]["performance_parts"] == "161.00"
    else:
        change_first_row("notes.csv", "record_id", "EXTRA-MATCH", append=True)
        loaded = load_shift(tmp_path)
        assert any(link.record_id == "EXTRA-MATCH" for link in loaded.stop_matches[0].evidence)
        result = calculate_oee(loaded)
        assert result.oee == Fraction(19, 25)
        assert result.stop_seconds == 3000
        assert result.to_api()["losses"]["availability_parts"] == "200.00"
