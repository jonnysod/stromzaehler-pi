#!/usr/bin/env python3
"""Test series: takes one photo per call (cron, once per minute).

Uses the same capture as the live system (tick._take_photo), so the series
contains exactly the photos tick would see in operation.

File name: UTC timestamp in basic format, e.g. 20261116T140300Z.jpg.
The photo is first written under a hidden name and then renamed, so an
abort never leaves a half-written file with a valid name.
"""
import fcntl
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tick import _take_photo  # noqa: E402
import settings  # noqa: E402

SERIES_DIR = Path(settings.SERIES_DIR)
LOCK_PATH = SERIES_DIR / ".foto_serie.lock"
LOG_PATH = SERIES_DIR / "foto_serie.log"


def _setup_logger():
    # Own logger with its own handler, so a logging configuration done when
    # importing tick does not interfere here.
    log = logging.getLogger("foto_serie")
    log.setLevel(logging.INFO)
    log.propagate = False
    handler = logging.FileHandler(LOG_PATH)
    formatter = logging.Formatter(
        "%(asctime)sZ %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
    )
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    log.addHandler(handler)
    return log


def main():
    SERIES_DIR.mkdir(parents=True, exist_ok=True)
    log = _setup_logger()

    with open(LOCK_PATH, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.warning("previous run still active, minute skipped")
            return 1

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        final = SERIES_DIR / f"{ts}.jpg"
        # Keep the .jpg extension: rpicam-still derives the format from it.
        part = SERIES_DIR / f".{ts}.part.jpg"

        try:
            _take_photo(str(part))
            os.replace(part, final)
        except Exception:
            log.exception("Capture failed: %s", ts)
            part.unlink(missing_ok=True)
            return 1

        log.info("%s %d bytes", final.name, final.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
