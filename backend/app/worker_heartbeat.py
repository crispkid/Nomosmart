"""Worker liveness file for container probes (CHG-537 PROBE537-001).

The worker touches HEARTBEAT_FILE on every Celery heartbeat (`heartbeat_sent`, about every 2 seconds), which fires from
the worker's own event loop: a stuck loop stops the file from changing. The probe only reads the file's age, so it no
longer starts a Celery app and a broker connection every 20-30 seconds.

    python -m app.worker_heartbeat [--max-age SECONDS]   # exit 0 when fresh, 1 when stale or missing

The file lives in a directory of its own (CHG-547 HEART547-001), set by NOMOSMART_WORKER_HEARTBEAT_DIR (default
/run/nomosmart-worker): Compose mounts a tmpfs there for the Worker only, Helm a memory emptyDir, and the image creates
the default directory for deployments that mount nothing. The Worker takes the directory from Settings
(`worker_heartbeat_dir`, same variable and default); the probe reads the variable itself.

This module imports only the standard library so the probe stays cheap.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

HEARTBEAT_DIR_ENV = "NOMOSMART_WORKER_HEARTBEAT_DIR"
DEFAULT_HEARTBEAT_DIR = "/run/nomosmart-worker"
HEARTBEAT_NAME = "nomosmart-worker-heartbeat"
MAX_AGE_SECONDS = 60


def heartbeat_file(directory: str | None = None) -> Path:
    """The heartbeat file in `directory`, else in the configured directory; the directory must be absolute."""
    path = Path(directory or os.environ.get(HEARTBEAT_DIR_ENV) or DEFAULT_HEARTBEAT_DIR)
    if not path.is_absolute():
        raise ValueError(f"{HEARTBEAT_DIR_ENV} must be an absolute path")
    return path / HEARTBEAT_NAME


def touch(path: Path | None = None) -> None:
    path = path or heartbeat_file()
    path.parent.mkdir(mode=0o700, exist_ok=True)  # mounted or image-created in containers; never its parents
    path.touch(exist_ok=True)
    os.utime(path)  # an existing file gets the current time too


def is_fresh(path: Path | None = None, max_age: float = MAX_AGE_SECONDS, *, now: float | None = None) -> bool:
    path = path or heartbeat_file()
    try:
        modified = path.stat().st_mtime
    except OSError:
        return False
    return ((now if now is not None else time.time()) - modified) <= max_age


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exit 0 when the worker heartbeat file is fresh.")
    parser.add_argument("--max-age", type=float, default=MAX_AGE_SECONDS)
    parser.add_argument("--file", type=Path, default=None, help=f"default: ${HEARTBEAT_DIR_ENV}/{HEARTBEAT_NAME}")
    arguments = parser.parse_args(argv)
    try:
        return 0 if is_fresh(arguments.file, arguments.max_age) else 1
    except ValueError as error:  # a relative directory setting fails the probe
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
