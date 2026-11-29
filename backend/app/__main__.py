import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from backend.app.imports import ImportValidationError, load_shift
from backend.app.oee import calculate_oee


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a local shift bundle and calculate OEE")
    parser.add_argument("csv_directory", type=Path)
    args = parser.parse_args()
    try:
        bundle = load_shift(args.csv_directory)
    except ImportValidationError as exc:
        error = {
            "code": "IMPORT_VALIDATION_FAILED",
            "message": "The shift bundle contains invalid or missing data.",
            "details": {"issues": [asdict(issue) for issue in exc.issues]},
        }
        print(json.dumps({"error": error}), file=sys.stderr)
        return 2

    shift = bundle.shift
    result = {
        "machine_id": shift.machine_id,
        "source_shift_id": shift.shift_id,
        **calculate_oee(bundle).to_api(),
    }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
