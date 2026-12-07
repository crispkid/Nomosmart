"""Worker liveness file for container probes (CHG-537 PROBE537-001).

The worker touches HEARTBEAT_FILE on every Celery heartbeat (`heartbeat_sent`, about every 2 seconds), which fires from
the worker's own event loop: a stuck loop stops the file from changing. The probe only reads the file's age, so it no
longer starts a Celery app and a broker connection every 20-30 seconds.

    python -m app.worker_heartbeat [--max-age SECONDS]   # exit 0 when fresh, 1 when stale or missing

This module imports only the standard library so the probe stays cheap.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

HEARTBEAT_FILE = Path("/tmp/nomosmart-worker-heartbeat")
MAX_AGE_SECONDS = 60


def touch(path: Path = HEARTBEAT_FILE) -> None:
    path.touch(exist_ok=True)
    os.utime(path)  # an existing file gets the current time too


def is_fresh(path: Path = HEARTBEAT_FILE, max_age: float = MAX_AGE_SECONDS, *, now: float | None = None) -> bool:
    try:
        modified = path.stat().st_mtime
    except OSError:
        return False
    return ((now if now is not None else time.time()) - modified) <= max_age


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exit 0 when the worker heartbeat file is fresh.")
    parser.add_argument("--max-age", type=float, default=MAX_AGE_SECONDS)
    parser.add_argument("--file", type=Path, default=HEARTBEAT_FILE)
    arguments = parser.parse_args(argv)
    return 0 if is_fresh(arguments.file, arguments.max_age) else 1


if __name__ == "__main__":
    sys.exit(main())
