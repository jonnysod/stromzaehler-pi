# stromzaehler-pi – Status

## Current state

**In production since 2026-12-01** (evening, UTC). Cron runs `tick.py` every minute and
`consolidate.py` every quarter hour on the Pi, with the jomjol reader. Entries are committed and
pushed to the private data repo `stromzaehler-daten`, whose history starts with
`chore: start production data`.

**Code on the Pi:** `main` up to `466ed22` (dashboard navigation and entry cache), as of
2026-12-04. Check with `git -C ~/stromzaehler-pi log -1 --oneline`.

**On `main`, not on the Pi:** nothing.

**`config.py` on the Pi:** recreated from `config.example.py` on 2026-12-04 for the dashboard
constants. It differs in `INITIAL_VALUE`, `INITIAL_VALUE_TIMESTAMP` and
`KIPP_RELATIVE_CONFIDENCE = True`, kept as it was; the test bench numbers were computed with
`True` as well (no difference for jomjol).

**Crontab:** venv Python, output to the journal (see Runbook). **Dashboard service:** system
Python.

**Next:**
- Dashboard: watch live mode pick up the quarter hours over a day; measure the page load on the
  Pi as entries accumulate (Backlog → Ideas → Dashboard).
- Photo size in the data repo (Backlog → Open plans).
- Pi dropouts: run the probes on the next occurrence (Backlog → Known defects).
- Remove Tesseract once jomjol has written correctly for about a week, i.e. from about
  2026-12-08 (Backlog → Open plans).

Then: phase 6 (dashboard on the internet) and phase 7 (spot price comparison).
