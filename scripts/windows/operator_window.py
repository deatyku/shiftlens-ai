"""Entry point for an authorized operator window on the existing local backend."""
from argparse import ArgumentParser
from pathlib import Path
import sys


def main():
    repository = Path(__file__).resolve().parents[2]
    parser = ArgumentParser()
    parser.add_argument("--site-packages", type=Path, required=True)
    args = parser.parse_args()
    packages = args.site_packages.resolve(strict=True)
    if not packages.is_dir() or packages.name != "site-packages":
        parser.error("Expected the existing locked Python dependencies directory")
    sys.path[:0] = [str(repository), str(packages)]

    import uvicorn

    uvicorn.run("backend.app.main:app", host="127.0.0.1", port=48080, access_log=False)


if __name__ == "__main__":
    main()
