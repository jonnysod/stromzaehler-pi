"""Default value of every parameter.

The scripts do not import this file directly but settings.py: these defaults,
overridden by the optional local config.py next to this file. config.py holds
only the values of one machine that differ from here (on the Pi:
INITIAL_VALUE and INITIAL_VALUE_TIMESTAMP), never parameters of the method, so
the test bench measures what runs in production. `python3 check_config.py`
shows what config.py changes.

A new constant goes here, with a comment. A dict in config.py replaces the
whole dict here; to change single keys:
    from defaults import GATE_MIN_CONF
    GATE_MIN_CONF = {**GATE_MIN_CONF, "jomjol": 60}

Only the standard library may be imported here: the dashboard runs with the
system Python.
"""
from os.path import expanduser as _expand

# ---------------------------------------------------------------------------
# Paths (data repo and volatile working files)
# ---------------------------------------------------------------------------

# Local clone of the data repo (e.g. stromzaehler-daten)
DATA_REPO_DIR = _expand("~/stromzaehler-daten")

# Ring buffer: frame JSON (gitignored, volatile)
RING_BUFFER_PATH = _expand("~/stromzaehler-daten/tick_state.json")

# Boundary photo: left here by tick(keep_photo=True), taken over by consolidate
KEEP_PHOTO_PATH = _expand("~/stromzaehler-daten/boundary.jpg")

# Raw frame log: JSONL, one line per frame (gitignored, rotating, 2 x 2 MB)
RAW_FRAMES_LOG_PATH = _expand("~/stromzaehler-daten/raw_frames.jsonl")

# ---------------------------------------------------------------------------
# Ring buffer & consolidation
# ---------------------------------------------------------------------------

# Maximum number of frames in the ring buffer (reserve: ~45 min, independent of cron)
RING_BUFFER_SIZE = 45

# How many of the newest frames consolidate() uses for the vote
CONSOLIDATE_LOOKBACK = 30

# ---------------------------------------------------------------------------
# Reader: what reads the digits
# ---------------------------------------------------------------------------

# "jomjol": CNN model from AI-on-the-edge (continuous value per roll)
# "tesseract": OCR as before (whole digit per box)
READER = "jomjol"

# jomjol models, relative to the repo directory (or absolute).
# dig-cont gives the value, class11 only a raw value for comparisons
# (None = don't run class11).
JOMJOL_MODEL = "models/dig-cont_0900_s3_q.tflite"
JOMJOL_CLASS11_MODEL = "models/dig-class11_1910_s2_q.tflite"

# Gate 1 "recognized", per reader, because the confidences are not comparable:
#   tesseract: Tesseract confidence. Deliberately low - correct reads often
#              have conf ~5 when blurry, misreads often 0.
#   jomjol   : round(100 * (p(n) + p(neighbour))), see boxen.jomjol_decode.
# A read counts for the staircase only from this confidence on. Tune on real data.
GATE_MIN_CONF = {"tesseract": 5, "jomjol": 50}

# ---------------------------------------------------------------------------
# Kipp rule (rolling back the tail anchor in the staircase, see consolidate.py)
# ---------------------------------------------------------------------------

# After this many contradicting frames that are monotone among themselves
# (since the last sufficiently sure confirmation of the history), the tail
# anchor is kipped.
KIPP_AFTER = 3

# Contradicting frames count only if their confidence is at least as high as
# the highest of the reads a kipp would drop. On the reference series this
# helps only the Tesseract reader and changes nothing for jomjol; it goes
# together with the Tesseract reader.
KIPP_RELATIVE_CONFIDENCE = True

# Assumed maximum household load in watts. Sets the step limit per frame
# (ceil(MAX_POWER_W * elapsed_min / 60) Wh, 1-minute floor against NTP jumps
# back in time) and the plausibility between two entries
# (MAX_POWER_W * elapsed_min / 60 Wh). Raise for a wallbox/heat pump.
MAX_POWER_W = 10000

# ---------------------------------------------------------------------------
# Plausibility & initial value
# ---------------------------------------------------------------------------

# Initial value read by hand, as a Wh integer, used when there is no
# (plausible) measurement yet or the last one is older than
# SEARCH_DAYS_FOR_PLAUSIBLE_DATA. Set both in config.py on the machine that
# writes entries.
# Example: reading 1234.5 kWh -> seven digits 0012345 -> 1234500 Wh
INITIAL_VALUE = 0
INITIAL_VALUE_TIMESTAMP = "2026-01-01T00:00:00Z"

# Only for the old path capture.py. consolidate.py derives plausibility from
# MAX_POWER_W.
MAX_PLAUSIBLE_INCREASE_PER_15_MIN = 5000

# How many days back to search for the last plausible measurement.
SEARCH_DAYS_FOR_PLAUSIBLE_DATA = 7

# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

# Quick picks for the window length, in hours, shown in this order. Labels are
# derived: from 48 h on, a whole number of days is shown in days ("7 T"),
# everything else in hours ("6 h").
DASHBOARD_SPANS_H = [3, 6, 24, 168, 720]

# Window length on page load, in hours. The page starts in live mode.
DASHBOARD_DEFAULT_SPAN_H = 24

# ---------------------------------------------------------------------------
# Test bench and calibration (not used in normal operation)
# ---------------------------------------------------------------------------

# Set to True to write 7 TIF crops per frame (mind the SD card wear!).
# Only while calibrating; no retention is set up for the target directory.
DEBUG_BOX_CROPS = False

# Target directory for the TIF crops (gitignored)
DEBUG_BOX_CROPS_DIR = _expand("~/stromzaehler-daten/debug_crops")

# Target directory of foto_serie.py (one photo per minute for a test series)
SERIES_DIR = _expand("~/rohfotos")
