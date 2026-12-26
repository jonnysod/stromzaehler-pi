# stromzaehler-pi – Backlog

## Open plans

### Photo size in the data repo (next topic)
About 270 KB × 96 photos a day ≈ 25 MB a day ≈ 9 GB a year. GitHub recommends repos below 1 GB,
strongly below 5 GB. Every quarter hour keeps its photo: the dashboard shows the photos of a
tapped interval (decided 2026-12-26). Options: crop roughly to the digit row and store grey (about
60 KB, at quality 60 about 37 KB → 1.3–2 GB a year); photos locally or on a NAS with only the hash
in the repo, where the dashboard must still reach them. To weigh against "verifiable": how much of the meter must a photo show to
count as evidence?

### Remove Tesseract
When jomjol has written correctly for about a week (from about 2026-12-08), in its own commit:
- simplify the reader abstraction in `boxen.py` (`process_box`, `ocr_tif`, multi-crop,
  `select_max_conf`);
- switch `boxen_test.py` to jomjol; drop or switch `boxen_scan.py`; drop `measure_levels.py`;
- remove `capture.py` and `MAX_PLAUSIBLE_INCREASE_PER_15_MIN`;
- drop `--reader tesseract` and its cache in the test bench, and `tesseract-ocr` from the Runbook;
- move "Tesseract as reader" to Architecture → Removed, with the reason from Architecture → Reader;
- drop the kipp option `KIPP_RELATIVE_CONFIDENCE` (`defaults.py`): its code in `_try_kipp`,
  `--kipp-relative-confidence` in `replay_consolidate.py` and the off/on loop in `eval_series.py`.
  It only paid off with Tesseract (2026-12-09, `eval_series.py <testdata>/serie-20261115 --chained`,
  corrected: Tesseract 49 off / 57 on, jomjol 71/71 either way), and it trusts confidence, which
  does not separate right from wrong reads. With jomjol 85 % of the `Z` reads have conf 100, so the
  bar is almost always 100. Until then it is on by default.

### Phase 7: spot price comparison and notifications
Open: compare the fixed tariff with spot prices per quarter hour.

## Backlog

### Known defects
- **Pi unreachable over ssh** ("Operation timed out"), twice within a few days (late Nov 2026);
  power cycle needed. The SD card was 8 % full. Candidates: WLAN power save, under-voltage. On the
  next occurrence, before the power cycle if the console works: `vcgencmd get_throttled`,
  `iw wlan0 get power_save`; after it: `journalctl --list-boots`, `journalctl -b -1` (the journal
  is persistent).
- **Anchor fails on the bent band edge.** On one photo (2026-12-01): `band top edge: only 7/16
  strips agree`. On the right, 5 strips hit another edge (top of the `Z` window, kWh field, `d6`),
  and the lens bends the band edge by about ±5 px while the tolerance is 4 px. Not seen in
  production in the current camera position. On the next occurrence: keep the photo and look at
  which strips disagree. Options: reuse the last good anchor; use only strips left of the `Z`
  frame; allow a bent edge (polynomial fit).
- **Anchor drift.** On 2026-12-01, `dy` went from about −3 (14–16 UTC) to about −5 (21 UTC), `dx`
  stayed constant. Watch whether the tape gives way: `anchor dx=…` in
  `journalctl -t stromzaehler-tick`.
- **Retention of `debug_crops/` was never set up.** It was planned via `systemd-tmpfiles`; on
  2026-12-01 the folder held 1.8 GB in 37 737 files. Set it up before the next
  `DEBUG_BOX_CROPS = True`.

### Decided, not built
*(One line each, with the reason that carries the decision.)*

**Reading**
- **`class11` in consolidate** — `Z` is "N" in 2203 of 3669 photos, which leaves gaps.
- **`argmax` per roll** — wrong in the middle of a carry, and the decimal of `Z` is lost.
- **Passing a roll's fraction on without restriction** — `Z` near x.5 outside a carry tips `d6`
  (62–63 of 71).
- **Several crops per frame as candidates for consolidate** (Tesseract era) — crops of one photo are
  not independent votes, and more candidates make an accidental "legal successor" likelier.
  Superseded by jomjol.

**Value**
- **Noise tolerance up to 100 Wh** — the kipp rule no longer sees "one `Z` digit too high".
- **Seed anchor from earlier entries** — changes nothing, even with an anchor known to be right:
  forward misreads are legal steps, and systematic ones tip the anchor (measured 2026-12-01).
- **`raw` in the ring buffer** — the raw log would then cover only about 15 h, and consolidate does
  not need `raw`.
- **Kalman filter** — the states are discrete and monotone, and the errors are outliers rather than
  Gaussian noise.

**Platform**
- **Elixir/OTP daemon** — far too much for a 512 MB Pi.
- **ESP32-CAM** — no Linux, Python or git.
- **Netlify PWA** — the token would reach the browser.
- **Port forwarding to the dashboard** — it would put the Flask development server, without a
  login, on the internet, and readings show when someone is at home.

### Ideas and improvements

**Value**
- **Isotonic regression** instead of "the tail anchor keeps the highest value" — removes the upward
  bias of up to 40 Wh. Compare on the test bench.
- **HMM/Viterbi** as an alternative to the staircase — the test bench exists now; reassess if jomjol
  ever writes wrong entries.
- **`class11` "N" as a carry signal** — not needed with the overhang rule; reassess only if the rule
  fails.
- **Time sanity trimming in consolidate** against a cold boot or a long outage — reassess after the
  first long outage.

**Dashboard**
- **kWh per day for long windows** — average power stays comparable across bucket sizes, but for
  weeks and months energy per day is easier to read. It would be a second unit on the page.
- **Range filter in the API** (`?from=…&to=…`) — the page loads every entry on each load, about
  35 000 after a year. The folder names are sortable timestamps, so the server can skip entries
  outside the window without opening them. Measure the load on the Pi first.
  The same idea for live mode: `?since=…` returns only entries after the newest one the page
  holds, plus the newest two again, because consolidate may still rewrite the newest. Keeping
  entries in the browser across page loads (localStorage) is not worth it: a restart of the
  service would no longer empty every cache, and the rule about the newest entries would live in
  Python and JS.

**Integrity**
- **Write `entry.json` atomically** (temp file + `os.replace`, like the ring buffer) — for a few
  milliseconds a reader sees an empty or half file. The dashboard skips such a file; any other
  reader of the data repo would not.
- **OpenTimestamps** — relevant only if readings ever have to hold up towards the grid operator.

**Hardware**
- **3D-printed camera mount** — currently tape. After any change of position, check the anchor.
- **1–2 mm more distance** — would give the lens position some reserve (currently one step to the
  stop).
