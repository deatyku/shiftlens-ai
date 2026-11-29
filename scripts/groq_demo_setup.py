"""Inspect the pinned demo inputs and optionally seed the shared local ledger database."""

from argparse import ArgumentParser
import json
from pathlib import Path
from uuid import UUID

from backend.app import analysis, groq_demo, persistence
from backend.app.imports import load_shift
from backend.app.local_admin import create_actor


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("s01", type=Path, help="Participant data directory basic/S01")
    parser.add_argument("--seed", action="store_true", help="Import both demo shifts on the existing shared database")
    args = parser.parse_args()
    bundles = (load_shift(args.s01), load_shift(Path(__file__).resolve().parents[1] / "docs/demo-fixture"))
    if tuple(bundle.bundle_sha256 for bundle in bundles) != (groq_demo.S01_BUNDLE, groq_demo.FIXTURE_BUNDLE):
        parser.error("Unexpected S01 or demo fixture SHA-256")
    prompt = analysis.load_prompt(demo=True)
    if prompt is None:
        parser.error("Approved prompt is missing or differs")
    events = {}
    for bundle in bundles:
        for stop in bundle.stop_matches:
            sources = [{"evidence_id": item.record_id, "kind": item.kind, "text": item.text} for item in stop.evidence]
            payload, _ = analysis.evidence_payload(UUID(int=1), sources)
            reserve = analysis.request_reserve(analysis.groq_request(payload, prompt, "offline-budget-placeholder", demo=True))
            events[stop.state.record_id] = (bundle.bundle_sha256, reserve)
    if events != groq_demo.EVENTS:
        parser.error("Actual wire reserves differ from the admitted demo plan")
    daily_tokens = sum(reserve for _, reserve in events.values())
    report = {"contract_sha256": groq_demo.fingerprint(analysis.admission_id("0" * 64)),
              "events": {name: {"bundle_sha256": digest, "reserve": reserve} for name, (digest, reserve) in events.items()},
              "per_day": {"attempts": len(events), "reserve": daily_tokens},
              "jury_total": {"attempts": 2 * len(events), "reserve": 2 * daily_tokens},
              "including_acceptance": {"attempts": 3 * len(events), "reserve": 3 * daily_tokens}}
    if args.seed:
        engine = persistence.engine_from_env()
        if ((engine.url.host, engine.url.port, engine.url.database) != ("127.0.0.1", 15436, "shiftlens_eval")
                or not persistence.schema_ready(engine)):
            parser.error("Use the existing shared shiftlens_eval database at 127.0.0.1:15436")
        actor = create_actor(engine, "MAINTAINER")
        report["shifts"] = {bundle.shift.shift_id: persistence.store_import(engine, bundle, actor)[0]["shift_id"]
                            for bundle in bundles}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
