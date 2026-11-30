"""Run the scheduled launcher in one process and keep bounded, secret-free lifecycle logs."""
import argparse
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

from port_lease import coordinated


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--coordination-root", type=Path)
    parser.add_argument("--operator", action="store_true")
    parser.add_argument("--operator-stop-task")
    parser.add_argument("script", type=Path)
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.operator and args.coordination_root is None or args.operator_stop_task and not args.operator:
        parser.error("Operator mode requires a coordination directory")

    try:
        with coordinated(args.coordination_root, args.operator, args.operator_stop_task) as acquired:
            return run(args) if acquired else 75 if args.operator else 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Recovery handoff failed ({type(error).__name__}).", file=sys.stderr)
        return 1


def run(args):

    args.log.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(args.log, maxBytes=128 * 1024, backupCount=2, encoding="utf-8")
    timestamp = logging.Formatter("%(asctime)sZ %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")
    timestamp.converter = time.gmtime
    handler.setFormatter(timestamp)
    logger = logging.getLogger("shiftlens.recovery")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    pid, code, reason = os.getpid(), 0, "normal"
    logger.info("START pid=%d", pid)
    try:
        path = args.script.resolve()
        sys.argv = [str(path), *args.arguments]
        sys.path.insert(0, str(path.parent))
        runpy.run_path(str(path), run_name="__main__")
    except SystemExit as stopped:
        code = stopped.code if isinstance(stopped.code, int) else int(stopped.code is not None)
        reason = "SystemExit"
    except KeyboardInterrupt:
        code, reason = 130, "KeyboardInterrupt"
    except Exception as error:
        code, reason = 1, type(error).__name__
    finally:
        logger.info("END pid=%d exit=%d reason=%s", pid, code, reason)
        logger.removeHandler(handler)
        handler.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
