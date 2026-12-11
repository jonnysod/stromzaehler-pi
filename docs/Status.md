# stromzaehler-pi – Status

## Current state

**In production since 2026-12-01** (evening, UTC). Cron runs `tick.py` every minute and
`consolidate.py` every quarter hour on the Pi, with the jomjol reader. Entries are committed and
pushed to the private data repo `stromzaehler-daten`, whose history starts with
`chore: start production data`.

**Code on the Pi:** `main` up to `ad24b6e` (parameters in `defaults.py`, optional local
`config.py`), as of 2026-12-11. Check with `git -C ~/stromzaehler-pi log -1 --oneline`.

**On `main`, not on the Pi:** nothing.

**`config.py` on the Pi:** only `INITIAL_VALUE` and `INITIAL_VALUE_TIMESTAMP`, checked with
`python3 check_config.py` on 2026-12-11. The effective values are the same as before the switch.

**Crontab:** venv Python, output to the journal (see Runbook). **Dashboard service:** system
Python.

**Next:**
- Remove Tesseract, together with the kipp option `KIPP_RELATIVE_CONFIDENCE`; due since about
  2026-12-08 (Backlog → Open plans).
- Delete the backups of the config switch on the Pi after a quiet day: `~/config.py.vorher`,
  `~/werte-vorher.txt`, `~/werte-nachher.txt`.
- Dashboard: watch live mode pick up the quarter hours over a day; measure the page load on the
  Pi as entries accumulate (Backlog → Ideas → Dashboard).
- Photo size in the data repo (Backlog → Open plans).
- Pi dropouts: run the probes on the next occurrence (Backlog → Known defects).

Then: phase 7 (spot price comparison).
