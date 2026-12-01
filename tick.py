#!/usr/bin/env python3
"""
Per-minute collector for the electricity meter.

Run via cron:
  1-14,16-29,31-44,46-59 * * * *  /home/jonny/venv-litert/bin/python /home/jonny/stromzaehler-pi/tick.py

Per run (__main__):
  1. Take the exclusive lock (if taken: exit quietly)
  2. Call tick(keep_photo=False)
  3. Release the lock

tick(keep_photo):
  1. Take a photo (IR LED on/off, rpicam-still)
  2. Locate the meter in the photo (locate_boxes: anchor vs REF_ANCHOR, BOXES
     moved), then read all 7 boxes (read_boxes from boxen.py). No anchor, no
     frame: boxes that were not moved would misread systematically.
  3. Build the frame, log it in full (with the reader's raw extras) and
     append it without raw to the ring buffer (cap RING_BUFFER_SIZE, atomic)
  4. Drop the photo (keep_photo=False) or leave it at the fixed path (True)

Nothing is committed. No entry.json. That is consolidate()'s job.
The lock is held by the caller - tick() never takes it itself (flock is not
reentrant, and consolidate already holds it when it calls tick()).

File paths (all gitignored, from config.py):
  RING_BUFFER_PATH    - active frame buffer (JSON)
  KEEP_PHOTO_PATH     - boundary photo for consolidate
  RAW_FRAMES_LOG_PATH - raw frame JSONL incl. raw (rotating)
"""
import fcntl
import json
import logging
import logging.handlers
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

import RPi.GPIO as GPIO

from boxen import anchor_shift, locate_boxes, read_boxes
from config import (
    DATA_REPO_DIR,
    RING_BUFFER_PATH,
    RING_BUFFER_SIZE,
    KEEP_PHOTO_PATH,
    RAW_FRAMES_LOG_PATH,
    DEBUG_BOX_CROPS,
    DEBUG_BOX_CROPS_DIR,
    READER,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
LED_PIN_01    = 17
LED_PIN_02    = 27
LOCK_PATH  = os.path.join(DATA_REPO_DIR, "tick.lock")
_TS_FMT    = "%Y-%m-%dT%H:%M:%S"   # without Z (appended by hand)
_TS_BASIC  = "%Y%m%dT%H%M%S"       # basic format for file names/labels

# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------
# The format ends in Z, so asctime must be UTC (logging uses local time by default).
logging.Formatter.converter = time.gmtime
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)sZ %(levelname)s %(message)s",
    datefmt=_TS_FMT,
)
log = logging.getLogger(__name__)

# Second logger: raw frames as JSONL, size-capped, separate from the INFO log.
# backupCount=1: active file + one rotated file ≈ 4 MB cap. With jomjol's raw
# model outputs a frame is about 1.1 KB, so that is about 2.5 days.
_frame_log = logging.getLogger("raw_frames")
_frame_log.propagate = False
_frame_handler = logging.handlers.RotatingFileHandler(
    RAW_FRAMES_LOG_PATH,
    maxBytes=2 * 1024 * 1024,
    backupCount=1,
    encoding="utf-8",
)
_frame_handler.setFormatter(logging.Formatter("%(message)s"))
_frame_log.addHandler(_frame_handler)
_frame_log.setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------

def _fmt(dt: datetime) -> str:
    """datetime → '2026-06-23T18:01:07Z'"""
    return dt.strftime(_TS_FMT) + "Z"


def _fmt_basic(dt: datetime) -> str:
    """datetime → '20260623T180107Z'  (basic format, for file names/labels)"""
    return dt.strftime(_TS_BASIC) + "Z"


# ---------------------------------------------------------------------------
# Lock
# ---------------------------------------------------------------------------

def _acquire_lock():
    """
    Tries an exclusive non-blocking lock on LOCK_PATH.
    Returns the open file object, or None if it is taken.
    The lock stays held until the process ends / close().
    """
    lf = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lf
    except BlockingIOError:
        lf.close()
        return None


# ---------------------------------------------------------------------------
# Take a photo
# ---------------------------------------------------------------------------

def _take_photo(path: str) -> None:
    """
    Takes a full raw photo and writes it to `path`.
    IR LED on → wait → rpicam-still → LED off.
    GPIO is always cleaned up (finally).
    """
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(LED_PIN_01, GPIO.OUT)
    GPIO.setup(LED_PIN_02, GPIO.OUT)
    try:
        GPIO.output(LED_PIN_01, True)
        GPIO.output(LED_PIN_02, True)
        time.sleep(0.5)
        subprocess.run(
            [
                "rpicam-still",
                "--autofocus-mode", "manual",
                # +9 dpt close-up lens in front; 14 = best compromise across all digits
                # (field curvature: edges peak at ~12, center at 15 = hardware max)
                "--lens-position", "14",
                "--rotation", "180",
                "--width", "2304",
                "--height", "1296",
                "--quality", "80",
                "-o", path,
            ],
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
    finally:
        GPIO.output(LED_PIN_01, False)
        GPIO.output(LED_PIN_02, False)
        GPIO.cleanup()


# ---------------------------------------------------------------------------
# Ring buffer
# ---------------------------------------------------------------------------

def _load_buffer() -> dict:
    """Loads the ring buffer. Returns an empty structure if there is none."""
    if not os.path.isfile(RING_BUFFER_PATH):
        return {"frames": []}
    with open(RING_BUFFER_PATH, encoding="utf-8") as f:
        return json.load(f)


def _save_buffer(buf: dict) -> None:
    """Writes the buffer atomically: temp file → rename."""
    fd, tmp = tempfile.mkstemp(
        dir=os.path.dirname(RING_BUFFER_PATH), suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(buf, f)
        os.rename(tmp, RING_BUFFER_PATH)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Build a frame
# ---------------------------------------------------------------------------

def _make_frame(now: datetime, reads: dict, reader: str) -> dict:
    """
    Builds one frame record, as written to the raw frame log.

    reads  : {boxname: {"value", "conf", "raw"}} as returned by read_boxes()
    reader : the reader that produced reads ("jomjol" | "tesseract")
    t is a diagnostic label/join key, it does not drive any logic.
    """
    return {"t": _fmt(now), "reader": reader, "reads": reads}


def _fmt_reads(reads: dict) -> str:
    """Short log form of the reads: 'd1=0.00/100 ... Z=4.23/100' (value/conf)."""
    return " ".join(
        f"{name}={'-' if r['value'] is None else format(r['value'], '.2f')}/{r['conf']}"
        for name, r in reads.items()
    )


def _buffer_frame(frame: dict) -> dict:
    """The frame for the ring buffer: without raw. consolidate needs only
    value and conf; raw is for diagnosis and stays in the raw frame log."""
    return {
        **frame,
        "reads": {
            name: {"value": r["value"], "conf": r["conf"]}
            for name, r in frame["reads"].items()
        },
    }


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------

def tick(keep_photo: bool = False) -> None:
    """
    Takes a photo, reads all boxes and appends the frame to the ring buffer.

    keep_photo=False : the photo is deleted after reading (per-minute run).
    keep_photo=True  : the photo stays at KEEP_PHOTO_PATH (boundary run;
                       consolidate takes it over as foto.jpg in the entry folder).

    The lock must be held by the caller - tick() never takes it itself.
    """
    now = datetime.now(timezone.utc)
    debug_label = _fmt_basic(now) if DEBUG_BOX_CROPS else None

    # ── Take the photo ────────────────────────────────────────────────────
    if keep_photo:
        foto_path = KEEP_PHOTO_PATH
        cleanup_foto = False
    else:
        tmp = tempfile.NamedTemporaryFile(
            suffix=".jpg", dir=tempfile.gettempdir(), delete=False
        )
        tmp.close()
        foto_path = tmp.name
        cleanup_foto = True

    try:
        _take_photo(foto_path)
        boxes, anchor = locate_boxes(foto_path)   # AnchorError -> no frame
        reads = read_boxes(
            foto_path,
            debug_label=debug_label,
            debug_dir=DEBUG_BOX_CROPS_DIR if DEBUG_BOX_CROPS else None,
            boxes=boxes,
            reader=READER,
        )
        log.info("Frame %s: %s  anchor %s", _fmt(now),
                 _fmt_reads(reads),
                 anchor_shift(anchor))
    except Exception as e:
        log.error("Photo or reading failed: %s", e)
        if cleanup_foto:
            try:
                os.unlink(foto_path)
            except OSError:
                pass
        return
    finally:
        if cleanup_foto:
            try:
                os.unlink(foto_path)
            except OSError:
                pass

    frame = _make_frame(now, reads, READER)

    # ── Log the raw frame ─────────────────────────────────────────────────
    _frame_log.info(json.dumps(frame, ensure_ascii=False))

    # ── Update the ring buffer ────────────────────────────────────────────
    buf = _load_buffer()
    buf["frames"].append(_buffer_frame(frame))
    # Cut off the oldest frames when the cap is exceeded
    if len(buf["frames"]) > RING_BUFFER_SIZE:
        buf["frames"] = buf["frames"][-RING_BUFFER_SIZE:]
    _save_buffer(buf)

    log.info(
        "Frame appended to buffer (%d/%d). keep_photo=%s",
        len(buf["frames"]), RING_BUFFER_SIZE, keep_photo,
    )


# ---------------------------------------------------------------------------
# Entry point (per-minute run)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    lock = _acquire_lock()
    if lock is None:
        log.info("Lock taken - previous tick still running. Exiting.")
        sys.exit(0)

    try:
        tick(keep_photo=False)
    except Exception as e:
        log.exception("Unexpected error in tick(): %s", e)
        sys.exit(1)
    finally:
        lock.close()
