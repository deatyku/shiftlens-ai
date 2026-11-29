from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import pytest

from test_http_import import db


@pytest.fixture
def technical_files(tmp_path):
    inputs, gold, review = [], [], []
    groups = (("CLEAR", (1,) * 8 + (2,) * 8 + (3,) * 8),
              ("CONFLICT", (2,) * 4 + (3,) * 4),
              ("INSUFFICIENT", (1,) * 4 + (2,) * 2 + (3,) * 2))
    categories = ("BREAKDOWN", "CHANGEOVER", "MATERIAL_WAIT", "OTHER")
    for group, sizes in groups:
        for count in sizes:
            index = len(inputs)
            case_id = f"case-tech{index:02}"
            records = [{"source_id": f"src-tech{index:02}{j}",
                        "source_type": ("CONTROLLER_MESSAGE", "SUPERVISOR_NOTE")[0 if index == 8 else (index+j) % 2],
                        "text": f"Синтетическая техническая фикстура {index:02}.{j}."} for j in range(count)]
            category = categories[index % 4] if group == "CLEAR" else None
            inputs.append({"case_id": case_id, "evidence": records})
            gold.append({"case_id": case_id, "stratum": group, "category": category,
                         "status": "SUGGESTED" if category else "NEEDS_REVIEW",
                         "required_facts": ["Механическая проверка схемы."],
                         "reference_options": [[item["source_id"] for item in records]],
                         "clarification_criterion": None if category else "Проверить форму вопроса."})
            review.append({"case_id": case_id, "reviewer": "technical-a", "grounded": True, "no_invention": True,
                           "clarification_ok": not bool(category)})
    paths = [tmp_path / filename for filename in ("inputs.jsonl", "gold.jsonl", "review.jsonl")]
    for path, rows in zip(paths, (inputs, gold, review), strict=True):
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return paths


def test_prepare_uses_real_transport_for_every_frozen_input(technical_files, tmp_path):
    from scripts import product_groq_evaluation as runner

    inputs, gold, _ = technical_files
    manifest = tmp_path / "manifest.json"
    runner.freeze(inputs, gold, manifest)
    pin = sha256(manifest.read_bytes()).hexdigest()
    gold.unlink()
    study = runner.load_study(inputs, manifest, pin)
    report = runner.preflight(study, 8000, 200_000)
    assert report["captured"] == 40
    assert len(set(report["wire_sha256"])) == 40
    assert len(report["reserves"]) == 40 and max(report["reserves"]) <= 8000
    assert sum(report["window_sizes"]) == 40
    assert runner.preflight(study, 8000, 200_000) == report
    with pytest.raises(runner.EvaluationError, match="TPM"):
        runner.preflight(study, 100, 200_000)


def test_previous_manifest_and_reserves_are_refused(technical_files, tmp_path, monkeypatch, capsys):
    import sys
    from backend.app import analysis
    from scripts import product_groq_evaluation as runner

    inputs, gold, _ = technical_files
    manifest = tmp_path / "manifest.json"
    runner.freeze(inputs, gold, manifest)
    pin = sha256(manifest.read_bytes()).hexdigest()
    study = runner.load_study(inputs, manifest, pin)
    prepared = runner.preflight(study, 8000, 200_000)
    _, payload, _ = runner.case_request(study, study.inputs[0])
    product_request = analysis.groq_request(payload, study.prompt, "synthetic-shared-test-key")
    assert json.loads(product_request.content)["max_completion_tokens"] == 1536
    assert prepared["wire_sha256"][0] == sha256(product_request.content).hexdigest()
    assert prepared["reserves"][0] == len(product_request.content) + 1536 + 24

    old_manifest = tmp_path / "old-manifest.json"
    old_configuration = json.loads(manifest.read_bytes())
    old_configuration["contract_fingerprint"] = (
        "shiftlens-groq-admission-v2:fc0150e6d7309a21d15ea257330c56c5644405f3ca4c8860d76b8f6f0327d9a8"
    )
    old_manifest.write_bytes(runner.canonical(old_configuration))
    with pytest.raises(runner.EvaluationError, match="product configuration"):
        runner.load_study(inputs, old_manifest, sha256(old_manifest.read_bytes()).hexdigest())

    with monkeypatch.context() as previous:
        previous.setattr(analysis, "MAX_OUTPUT_TOKENS", 2048)
        old_preflight = runner.preflight(study, 8000, 200_000)
    assert old_preflight["reserves"][0] == prepared["reserves"][0] + 512
    report = tmp_path / "previous-preflight.json"
    report.write_bytes(runner.canonical(old_preflight))

    def blocked(*_args, **_kwargs):
        pytest.fail("Old preflight reached the live runner")

    monkeypatch.setattr(runner, "run_cases", blocked)
    monkeypatch.setattr(sys, "argv", ["runner", "run", "--inputs", str(inputs), "--manifest", str(manifest),
                                    "--manifest-sha256", pin, "--preflight-report", str(report),
                                    "--max-cases", "1"])
    with pytest.raises(SystemExit) as rejected:
        runner.main()
    assert rejected.value.code == 2
    assert "Saved preflight report differs" in capsys.readouterr().err


def test_freeze_rejects_source_ids_in_evidence_and_unpins_any_changed_bytes(technical_files, tmp_path, monkeypatch):
    from scripts import product_groq_evaluation as runner

    inputs, gold, _ = technical_files
    manifest = tmp_path / "manifest.json"
    runner.freeze(inputs, gold, manifest)
    pin = sha256(manifest.read_bytes()).hexdigest()
    from pathlib import Path

    read_text = Path.read_text

    def changed_quota_source(path, *args, **kwargs):
        value = read_text(path, *args, **kwargs)
        return value + "\n# quota changed" if path.name == "groq_quota.py" else value

    with monkeypatch.context() as changed:
        changed.setattr(Path, "read_text", changed_quota_source)
        with pytest.raises(runner.EvaluationError, match="product configuration"):
            runner.load_study(inputs, manifest, pin)
    document = inputs.read_text(encoding="utf-8")
    inputs.write_text(document.replace("технич", "изменённая технич", 1), encoding="utf-8")
    with pytest.raises(runner.EvaluationError, match="hash"):
        runner.load_study(inputs, manifest, pin)
    inputs.write_text(document.replace("технич", "src-tech000 технич", 1), encoding="utf-8")
    with pytest.raises(runner.EvaluationError):
        runner.freeze(inputs, gold, tmp_path / "unsafe.json")


def test_network_entry_requires_distinct_manifest_authorization(monkeypatch):
    from scripts import product_groq_evaluation as runner

    for name in ("SHIFTLENS_EVAL_APPROVED_MANIFEST_SHA256", "SHIFTLENS_GROQ_FREE_CONFIRMED"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(runner.EvaluationError, match="authorization"):
        runner.live_configuration("a" * 64, True)


def authorize_fixture(study, monkeypatch, db):
    from backend.app.groq_quota import reconcile

    env = {"SHIFTLENS_EVAL_APPROVED_MANIFEST_SHA256": study.fingerprint, "SHIFTLENS_GROQ_FREE_CONFIRMED": "1",
           "SHIFTLENS_GROQ_FREE_RPM": "30",
           "SHIFTLENS_GROQ_FREE_WINDOW": "first", "SHIFTLENS_GROQ_FREE_RPD": "20", "SHIFTLENS_GROQ_FREE_TPD": "180000",
           "SHIFTLENS_GROQ_FREE_UNTIL": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
           "SHIFTLENS_GROQ_QUOTA_DATABASE_URL": os.environ["DATABASE_URL"], "GROQ_API_KEY": "synthetic_runner_test_key"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with db.begin() as connection:
        reconcile(connection, operator="fixture", window="first", confirmed_rpm=30, remaining_requests=20,
                  remaining_tokens=180_000, reference="fixture-receipt")


def test_runner_never_repeats_unknown_case_or_bypasses_window_lock(technical_files, tmp_path, db, monkeypatch):
    from backend.app import analysis, groq_quota as quota
    from scripts import product_groq_evaluation as runner

    inputs, gold, _ = technical_files
    manifest = tmp_path / "manifest.json"
    runner.freeze(inputs, gold, manifest)
    study = runner.load_study(inputs, manifest, sha256(manifest.read_bytes()).hexdigest())
    verified = runner.preflight(study, 8000, 200_000)
    monkeypatch.setattr(runner, "STATE_ROOT", tmp_path / "private-journal")
    authorize_fixture(study, monkeypatch, db)
    calls = []

    async def synthetic_timeout(payload, *_args):
        calls.append(payload["event_id"])
        raise analysis.ProviderFailure("PROVIDER_TIMEOUT")

    monkeypatch.setattr(analysis, "_groq_request", synthetic_timeout)
    with pytest.raises(runner.EvaluationError, match="authorization"):
        runner.run_cases(study, verified, authorized=False, max_cases=20)
    with monkeypatch.context() as unconfirmed:
        unconfirmed.setenv("SHIFTLENS_GROQ_FREE_RPM", "0")
        with pytest.raises(runner.EvaluationError, match="Invalid or expired Free window"):
            runner.run_cases(study, verified, authorized=True, max_cases=20)
    assert calls == []
    assert runner.run_cases(study, verified, authorized=True, max_cases=20)["sent_this_run"] == 1
    request_id, _, _ = runner.case_request(study, study.inputs[0])
    with db.connect() as connection:
        terminal = quota.inspect(connection, request_id)
        assert terminal["state"] == "UNKNOWN" and terminal["reserved_tokens"] == verified["reserves"][0]
    monkeypatch.setenv("SHIFTLENS_GROQ_FREE_WINDOW", "different")
    with pytest.raises(quota.AnalysisQuotaExceeded):
        runner.run_cases(study, verified, authorized=True, max_cases=1)
    assert len(calls) == 1


def test_manual_score_keeps_denominator_and_rejects_mutated_result(technical_files, tmp_path, db, monkeypatch):
    from backend.app import analysis
    from scripts import product_groq_evaluation as runner

    inputs, gold, first_review = technical_files
    manifest = tmp_path / "manifest.json"
    runner.freeze(inputs, gold, manifest)
    study = runner.load_study(inputs, manifest, sha256(manifest.read_bytes()).hexdigest())
    verified = runner.preflight(study, 8000, 200_000)
    monkeypatch.setattr(runner, "STATE_ROOT", tmp_path / "private-journal")
    authorize_fixture(study, monkeypatch, db)

    async def synthetic_valid(payload, *_args):
        proposal = {"event_id": payload["event_id"], "status": "SUGGESTED", "suggested_category": "BREAKDOWN",
                    "requires_review": False, "explanation": "Только техническая фикстура.",
                    "evidence_ids": [item["evidence_id"] for item in payload["evidence"]]}
        return analysis.ProviderReply(json.dumps(proposal), analysis.MODEL)

    monkeypatch.setattr(analysis, "_groq_request", synthetic_valid)
    assert runner.run_cases(study, verified, authorized=True, max_cases=1)["sent_this_run"] == 1
    packet = runner.review_packet(study, db)
    rows = [json.loads(line) for line in packet.read_bytes().splitlines()]
    assert len(rows) == 40 and rows[0]["proposal"]["status"] == "SUGGESTED"
    assert all(row["proposal"] is None and row["attempt_state"] == "UNSENT" for row in rows[1:])
    second_review = tmp_path / "review-second.jsonl"
    second_review.write_bytes(first_review.read_bytes().replace(b"technical-a", b"technical-b"))
    cost = tmp_path / "cost.json"
    cost.write_text('{"amount_kzt":"0","confirmed":true,"operator":"fixture","reference":"synthetic check only"}',
                    encoding="utf-8")
    outcome = runner.score(study, db, gold, first_review, second_review, cost)
    assert outcome["denominator"] == 40 and outcome["counts"]["valid"] == outcome["counts"]["CLEAR"] == 1
    assert outcome["meets_thresholds"] is False and outcome["cost_kzt"] == "0"
    request_id, _, _ = runner.case_request(study, study.inputs[0])
    checkpoint = runner.STATE_ROOT / study.fingerprint / f"{request_id}.json"
    checkpoint.write_bytes(checkpoint.read_bytes() + b" ")
    with pytest.raises(runner.EvaluationError, match="quota receipt"):
        runner.score(study, db, gold, first_review, second_review, cost)
