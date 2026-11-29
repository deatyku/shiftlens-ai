import json
import os
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from test_http_import import auth, bundle, db
from test_slow_cycles import EXPECTED_WINDOWS


HISTORY = "/api/v1/history/shifts"


def test_history_checks_access_before_filter_or_uuid_validation(db):
    from backend.app.main import app

    with TestClient(app) as client:
        for path in (HISTORY + "?limit=0&machine_id=hidden", HISTORY + "/not-a-uuid",
                     HISTORY + f"/{uuid4()}/timeline", HISTORY + f"/{uuid4()}/slow-cycles"):
            for headers, code, expected in (
                ({}, "AUTH_REQUIRED", 401),
                (auth("master"), "FORBIDDEN", 403),
                ({"Authorization": "Bearer invalid"}, "AUTH_INVALID", 401),
            ):
                response = client.get(path, headers=headers)
                assert response.status_code == expected
                error = response.json()["error"]
                assert error["code"] == code and error["details"] == {}
                assert "hidden" not in response.text and "not-a-uuid" not in response.text
                assert response.headers["cache-control"] == "no-store"


@pytest.fixture
def imported_history(db, bundle, monkeypatch):
    from backend.app.imports import load_history
    from backend.app.main import app
    from backend.app.persistence import lookup_actor, store_history_import

    path = os.environ.get("HISTORY_CSV_DIR")
    if not path:
        pytest.fail("Set HISTORY_CSV_DIR to the participant advanced bundle")
    with TestClient(app) as client:
        seed = client.post("/api/v1/imports", files=bundle, headers=auth())
        assert seed.status_code == 201
    s01 = seed.json()
    actor = lookup_actor(db, "local-test-maintainer")
    history, created = store_history_import(db, load_history(Path(path)), actor["id"])
    assert created
    shifts = {shift["source_shift_id"]: shift for shift in (s01, *history["shifts"])}
    # Even explicit history hashes in the public variable cannot bypass the existing S01 restriction.
    monkeypatch.setenv("PUBLIC_BUNDLE_SHA256", ",".join(shift["bundle_sha256"] for shift in shifts.values()))
    return shifts


def test_history_filters_pages_and_hidden_shift_paths(imported_history):
    from backend.app.main import app

    s01 = imported_history["S01"]
    s10 = imported_history["S10"]
    hidden = s10["shift_id"]
    with TestClient(app, headers=auth()) as client:
        result = client.get(HISTORY).json()
        all_shifts = result["items"]
        assert set(item["source_shift_id"] for item in all_shifts) == set(imported_history)
        assert result["pagination"] == {"limit": 25, "offset": 0, "total": 10}
        page = client.get(HISTORY, params={"limit": 2, "offset": 2}).json()
        assert page["items"] == all_shifts[2:4]
        assert page["pagination"] == {"limit": 2, "offset": 2, "total": 10}
        assert client.get(HISTORY, params={"offset": 15}).json() == {
            "items": [], "pagination": {"limit": 25, "offset": 15, "total": 10},
        }
        selected = next(item for item in all_shifts if item["source_shift_id"] == "S10")
        assert client.get(HISTORY, params={"machine_id": selected["machine_id"], "product": selected["product"],
                                          "source_shift_id": "S10", "from": selected["start_at"],
                                          "to": selected["end_at"]}).json()["items"] == [selected]
        assert client.get(HISTORY, params={"to": min(item["start_at"] for item in all_shifts)}).json()["items"] == []
        for query in ("limit=101", "offset=-1", "machine_id=x&machine_id=y", "nonsense=1", "from=2026-11-01",
                      "from=2026-11-02T00:00:00Z&to=2026-11-01T00:00:00Z"):
            response = client.get(HISTORY + "?" + query)
            assert response.status_code == 422, query
            assert response.json()["error"]["details"] == {}
        for suffix in ("", "/timeline", "/slow-cycles"):
            assert client.get(f"{HISTORY}/{uuid4()}{suffix}").status_code == 404
            assert client.get(f"{HISTORY}/{hidden}{suffix}", headers=auth("master")).status_code == 403

    with TestClient(app) as public:
        for headers in ({}, auth("master")):
            response = public.get("/api/v1/shifts", headers=headers)
            assert [item["shift_id"] for item in response.json()["items"]] == [s01["shift_id"]]
            for suffix in ("", "/timeline", "/stop-events"):
                assert public.get(f"/api/v1/shifts/{hidden}{suffix}", headers=headers).status_code == 404


def test_history_metrics_and_slow_cycles_match_independent_audit(imported_history):
    from backend.app.main import app

    expected = {
        "S01": ("88.89", "90.00", "95.00", "76.00", 3000, "100.00", 4),
        "S02": ("88.89", "89.80", "98.41", "78.56", 3000, "100.00", 4),
        "S03": ("91.11", "90.24", "97.77", "80.39", 2400, "100.00", 4),
        "S04": ("93.78", "91.00", "97.19", "82.93", 1680, "100.00", 4),
        "S05": ("86.22", "91.37", "96.61", "76.11", 3720, "100.00", 4),
        "S06": ("92.67", "91.80", "96.00", "81.67", 1980, "100.00", 4),
        "S07": ("90.00", "89.63", "98.97", "79.83", 2700, "100.00", 4),
        "S08": ("91.11", "90.44", "98.41", "81.09", 2400, "100.00", 4),
        "S09": ("90.00", "90.74", "97.82", "79.89", 2700, "100.00", 4),
        "S10": ("89.14", "90.90", "97.21", "78.77", 2280, "77.78", 3),
    }
    proof = {}
    with TestClient(app, headers=auth()) as client:
        history_list = {item["source_shift_id"]: item for item in client.get(HISTORY).json()["items"]}
        for source, shift in imported_history.items():
            path = f"{HISTORY}/{shift['shift_id']}"
            detail = client.get(path).json()
            timeline = client.get(path + "/timeline").json()["items"]
            slow = client.get(path + "/slow-cycles").json()["items"]
            metrics, time, production = (detail[key] for key in ("metrics", "time", "production"))
            fields = tuple(metrics[key + "_percent"] for key in ("availability", "performance", "quality", "oee"))
            assert (*fields, time["stop_seconds"], detail["coverage_percent"], len(slow)) == expected[source]
            assert history_list[source]["metrics"] == metrics
            assert history_list[source]["coverage_percent"] == detail["coverage_percent"]
            assert [f"{item['start_at'][11:19]}/{item['end_at'][11:19]}/{item['cycle_count']}" for item in slow] == (
                EXPECTED_WINDOWS[source].split()
            )
            if source == "S01":
                assert (production["target_good"], production["good"], production["shortfall"]) == (1500, 1368, 132)
                public_detail = TestClient(app).get(f"/api/v1/shifts/{shift['shift_id']}").json()
                assert public_detail["metrics"] == metrics
                assert metrics["scope"] == "WHOLE_SHIFT" and metrics["full_shift_oee_percent"] == "76.00"
            elif source == "S06":
                assert (production["rejected"], production["produced"], production["reject_rate_percent"]) == (153, 3828, "4.00")
                peak = next(series for series in slow if series["max_duration_s"] == 33)
                assert peak["start_at"][11:19] == "14:12:36" and peak["end_at"][11:19] == "15:04:24"
                assert peak["duration_counts"]["33"] == 4 and peak["cycle_count"] == 97
            elif source == "S10":
                assert (time["unknown_seconds"], time["observed_seconds"], metrics["scope"]) == (6000, 21000, "OBSERVED_WINDOW")
                assert metrics["full_shift_oee_percent"] is None
                assert all(production[key] is None for key in ("shortfall", "plan_delta", "plan_completion_percent"))
                [gap] = [interval for interval in timeline if interval["kind"] == "NO_SIGNAL"]
                assert (gap["duration_seconds"], gap["event_id"]) == (6000, None)
                assert (gap["start_at"][11:19], gap["end_at"][11:19]) == ("12:08:00", "13:48:00")
                assert detail["losses"]["unknown_capacity_parts"] == "1000.00"
            proof[source] = {key: detail[key] for key in ("coverage_percent", "time", "production", "metrics", "losses")}
            proof[source]["slow_cycles"] = slow
        assert sum(len(item["slow_cycles"]) for item in proof.values()) == 39
        print("HISTORY_ACCEPTANCE=" + json.dumps(proof, ensure_ascii=False, sort_keys=True))
