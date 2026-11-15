#!/usr/bin/env python3
"""Testserie: nimmt pro Aufruf ein Foto auf (cron, einmal pro Minute).

Nutzt dieselbe Aufnahme wie der Live-Betrieb (tick._take_photo). Die Serie
enthält damit genau die Bilder, die tick im Betrieb sehen würde.

Dateiname: UTC-Zeitstempel im Basic-Format, z.B. 20261116T140300Z.jpg.
Das Foto wird erst unter einem versteckten Namen geschrieben und dann
umbenannt. Ein Abbruch hinterlässt also keine halbe Datei mit gültigem Namen.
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

SERIES_DIR = Path("/home/jonny/rohfotos")
LOCK_PATH = SERIES_DIR / ".foto_serie.lock"
LOG_PATH = SERIES_DIR / "foto_serie.log"


def _setup_logger():
    # Eigener Logger mit eigenem Handler, damit eine Logging-Konfiguration
    # beim Import von tick hier nicht hineinfunkt.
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
            log.warning("vorheriger Lauf noch aktiv, Minute übersprungen")
            return 1

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        final = SERIES_DIR / f"{ts}.jpg"
        # Endung .jpg behalten: rpicam-still leitet das Format aus der Endung ab.
        part = SERIES_DIR / f".{ts}.part.jpg"

        try:
            _take_photo(str(part))
            os.replace(part, final)
        except Exception:
            log.exception("Aufnahme fehlgeschlagen: %s", ts)
            part.unlink(missing_ok=True)
            return 1

        log.info("%s %d bytes", final.name, final.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
