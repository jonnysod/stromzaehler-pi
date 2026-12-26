# stromzaehler-pi – Architecture

What is built, and why. Where a single place in the code already explains something, this file
only points to it.

## Platform

### Meter

Landis+Gyr roll counter (mechanical, AC): six black rolls `d1`–`d6` (whole kWh) and one red roll
`Z` (0.1 kWh) in a white-framed window. The ambient light at the meter changes all the time, so
the camera brings its own IR light.

### Raspberry Pi, camera, LEDs

- Raspberry Pi 3A+ (512 MB RAM), Debian 13, Python 3.13.
- Camera Module 3 **NoIR**, about 45 mm in front of the meter, in a black cardboard housing held
  with tape (3D-printed mount: Backlog). LEDs glued and mount stabilised on 2026-12-01.
- Two IR LEDs IR333-A (940 nm, 20° beam), each through 220 Ω:
  ```
  GPIO 17 (pin 11) ── 220 Ω ── LED 1 + (long leg)
  GPIO 27 (pin 13) ── 220 Ω ── LED 2 + (long leg)
  LED − (short legs) ── GND
  ```
  Switched together around each photo (`tick._take_photo`).
- The camera module has M2 holes (not M2.5 like the Pi).

### Optics: close-up lens, lens position 14

- The Camera Module 3 focuses only down to `LensPosition` ≈ 15 dpt (about 6.7 cm). 45 mm would
  need 22; higher values are capped at 15 without a warning (measured Oct 2026: 15, 22 and 30 give
  the same photo). Hence a biconvex acrylic close-up lens (Ø 20.6 mm, about +9 dpt) sits directly
  in front of the camera lens. A loose lens with a gap was clearly worse.
- **14 is a compromise.** The simple lens has field curvature: the edges (`d1`, `Z`) are sharpest
  at 10–13, the centre (`d4`, `d5`) at 15. At 14 the weakest digit reaches at least about 83 % of
  its own optimum (focus series 10–15, Laplace sharpness per digit, Oct 2026). Only one step is
  left to the stop at 15.
- The camera stands parallel to the meter: the depth of field is only a few mm. If a reflection
  comes back, tilt up or down, not sideways. LEDs aligned parallel, so no LED spots in the photo.
- "Black" has to be black at 940 nm; many dyes are bright in IR. Check with a NoIR photo.
- The lens bends the top edge of the digit band by about ±5 px across the image. This limits the
  anchor (below).

### Two repositories

| Repo | Content | Visibility |
|---|---|---|
| `stromzaehler-pi` | code, models, `docs/` | public |
| `stromzaehler-daten` | photos, `entry.json` | private |

Readings with timestamps show when someone is at home. Photos and entries therefore stay in the
private repo, and **the code repo contains no readings or consumption values**; examples use
made-up numbers. Nor does it contain user names or host names: paths start at `~`.

## Project structure

```
boxen.py               single source for BOXES and REF_ANCHOR; anchor; both readers
tick.py                per-minute collector
consolidate.py         quarter-hour value, entry, commit and push; terms block at the top
dashboard.py           Flask dashboard (templates/index.html)
static/                dashboard modules: power.js, time_axis.js, drag_zoom.js
defaults.py            default of every parameter, commented
settings.py            effective settings: defaults.py, overridden by the local config.py
check_config.py        shows which config.py is loaded and what it changes
models/                jomjol models; source, version, checksums, licence in models/README.md
boxen_test.py          calibration: overlay, contact sheet, Tesseract check
boxen_anchor.py        BOXES and REF_ANCHOR moved onto a given photo
boxen_scan.py          Tesseract only: reads per trimmed box variant
measure_levels.py      Tesseract only: fixed level per box
replay_consolidate.py  test bench: one consolidate run from a photo series, with trace
eval_series.py         test bench: all reference times of a series against hand readings
foto_serie.py          one photo per call for a test series, with tick's capture
capture.py             old single-photo path from the Tesseract era, not in cron
docs/                  this documentation
```

**Removed, not to be reintroduced:**
- **Hash chain (`entry_hash`, `prev_hash`)** — git carries the integrity; a chain only pays off
  for a standalone export, and there is none. `image_hash` stays.
- **Majority classification of block and tail up front** — wrong order: the carry has to decide
  where the tail starts.
- **`carry_override_d6` note** — marked a wrong value instead of fixing it; obsolete with
  carry-first.
- **Fixed `(d6, Z)` tail** — breaks on a cascade such as `…59999 → …60000`.
- **Unrolling the tail greedily, without the kipp rule** — +1 ratchet: one forward misread lifts the
  tail anchor, and every correct read after it is rejected as a step back.
- **Window state file in tick** — knowledge of time belongs in consolidate.
- **Rounding a digit down while a carry runs (`ROLLING_FROM`)** — wrong at the start and end of a
  carry: `d6` read as 9.98 while it stands at 0 gives 9; `d6` = 5.000 with `Z` = 9.99 gives
  +1000 Wh. Four such frames tipped the staircase. Replaced by the overhang rule (below).

## Data model

### Values are Wh integers

Seven digits × 100 = Wh. Example: `0123456` → 12 345 600 Wh = 12 345.6 kWh. Everything from the tail
to `entry.json` is in Wh; the dashboard shows kWh.

### Read (per box, both readers)

`{"value": float | None, "conf": int, "raw": {...}}` with 0 ≤ `value` < 10. jomjol gives a
continuous value per roll, Tesseract whole digits. `raw` is reader-specific (jomjol: the 10 model
outputs `p`, the `class11` digit `c11` and its probability `p11`). consolidate reads only `value`
and `conf`, so it does not know which reader produced a frame.

### Frame

```json
{"t": "2026-12-01T20:54:59Z", "reader": "jomjol",
 "reads": {"d1": {"value": 1.0, "conf": 100}, "...": "...", "Z": {"value": 4.23, "conf": 100}}}
```

- **Ring buffer** (`tick_state.json`): the last `RING_BUFFER_SIZE` (45) frames **without** `raw`,
  about 320 B per frame, written atomically (temp file + rename).
- **Raw frame log** (`raw_frames.jsonl`): every frame **with** `raw`, about 1 KB per frame, rotating
  2 × 2 MB ≈ 2.5 days. Enough to recompute any run of that time.
- `t` is a label and join key. It never enters the value, except through the step limit.

### Entry (data repo)

```
data/20261201T204500Z/
  foto.jpg
  entry.json
```

```json
{"timestamp": "2026-12-01T20:45:00Z", "value_raw": 12345600, "plausible": true,
 "image_hash": "<sha256 of foto.jpg>", "note": "z_reconstructed_from_d6"}
```

- Folder name in basic format, `timestamp` in extended format; both are the quarter-hour boundary
  in UTC.
- `note` is optional: `z_reconstructed_from_d6`, `value_revised`.
- `INITIAL_VALUE` / `INITIAL_VALUE_TIMESTAMP` (a hand reading) stand in when there is no plausible
  entry within `SEARCH_DAYS_FOR_PLAUSIBLE_DATA`.

## Architecture decisions

### Configuration: defaults and machine values

Every parameter has its default in `defaults.py`; the scripts read the effective values through
`settings.py`. The optional `config.py` (not committed) holds only the values of one machine that
differ, on the Pi the hand reading `INITIAL_VALUE`, never a parameter of the method. So the test
bench measures what runs in production, and a new constant reaches every machine with `git pull`.
A separate test configuration was rejected: a second source for the same parameters drifts apart.
Parameters only the test and calibration tools use have their own section in `defaults.py`.

`config.py` is optional instead of importing the defaults itself, so a test system needs no local
file at all. The scripts report nothing about it on each run (tick runs every minute);
`check_config.py` shows on demand which file is loaded and what it changes.

### Collecting: tick and consolidate

#### The cron schedule gives exactly one photo per minute
tick runs at minutes 1–14, 16–29, 31–44, 46–59; consolidate runs at :00, :15, :30, :45 and takes the
boundary photo itself through `tick(keep_photo=True)`. No minute has two photos.

#### The caller holds the lock, never tick()
`flock` is not reentrant. consolidate holds the lock and calls `tick()` as a function; tick's
`__main__` takes it for the per-minute run.

#### tick is a silent collector
Photo → anchor → read → frame → ring buffer and raw log → photo deleted. No knowledge of time, no
entries, no commits. Everything that needs the order of frames lives in consolidate.

#### No anchor, no frame
If the meter cannot be located (`AnchorError`), tick writes no frame. Boxes that were not moved
would misread systematically, and systematic errors survive any vote.

### Locating the meter: the anchor

`BOXES` and `REF_ANCHOR` in `boxen.py` describe one reference photo. Every new photo measures its own
anchor: the top and bottom edge of the digit band (a line fit over 16 vertical strips) and the left
edge of the white frame around `Z`. The boxes are moved, rotated and scaled by the difference
(`locate_boxes`). Recalibrating is only needed when the anchor fails or the optics change.

- Limits are constants in `boxen.py` (at least 8 agreeing strips, outliers beyond 4 px dropped,
  scale and tilt bounds against `REF_ANCHOR`).
- Weak spot: the band edge is bent by the lens. On one photo (2026-12-01) only 7 of 16 strips agreed
  (Backlog → Known defects).
- In German chat, "Anker" means this image anchor only. The staircase has a tail anchor.

### Reader: jomjol models, Tesseract switchable

- `READER = "jomjol"` reads with `dig-cont_0900_s3_q.tflite` from AI-on-the-edge (continuous value
  per roll), unchanged and without retraining. Decoding follows jomjol's `DoubleHyprid10`
  (`boxen.jomjol_decode`).
- **Why not Tesseract:** its confidence does not separate right from wrong reads, and its misreads
  are systematic (1 ↔ 7, 0 → 6, reflections), so the vote over many frames cannot fix them. On
  `serie-20261115` (71 hand readings, measured 2026-11-30): jomjol 71/71, Tesseract 45/56
  (immediate / corrected).
- **`class11` only as a raw value:** in consolidate it leaves gaps, because `Z` stands between two
  digits ("N") in 2203 of 3669 photos.
- Gate 1 is set per reader (`GATE_MIN_CONF`): the confidences of the two readers are not comparable.
- The model is quantised (`_q`): `Z` comes in steps of roughly 0.1, i.e. about 10 Wh, so small
  steps back of 10–40 Wh are normal read noise (see noise tolerance).
- On the Pi 3A+ (`ai-edge-litert` 2.4.1): 4.5 ms per box, 42 MB RSS (Nov 2026).
- The models are licensed for private, non-commercial use only (`models/README.md`). For commercial
  use: remove `models/` and train own models.
- Tesseract stays switchable until it is removed (Backlog → Open plans).

### Value: Wh, carry-first, staircase

The rules are explained with examples in the module docstring of `consolidate.py` and at the
functions named below; this section keeps the reasons and the connections.

#### Order, not time
Unrolling works on the order of the frames; the lock serialises them. Time enters only through the
step limit, which bounds how far a step may go, not which frame comes first.

#### Carry-first
The carry decides where block and tail meet: unroll `Z`; if it overflowed, `d6` joins the tail; if
`d6` overflowed, `d5` joins, and so on. The tail is one Wh number including `Z` (period 10 000 Wh for
`[d6, Z]`); the block is a confidence-weighted vote. A cascade comes out as +1 without a special
case.

#### Overhang rule for whole digits (`_frame_digits`)
A roll turns only during the last tenth of its right neighbour's turn, and by exactly as much
(measured on `serie-20261115`: `d6` = 9 + (`Z` − 9)). So a digit is `round(value − overhang)`, with
the overhang of `Z` over 9, and whether the carry continues is decided by the digit just found (9 or
not), not by the raw value. Rejected alternatives: Removed (rounding down) and Backlog (`argmax`,
unrestricted passing on).

#### Staircase with kipp rule
A legal successor (case A) is mounted at once. A contradiction (case B) is only collected; after
`KIPP_AFTER` (3) contradictions that are monotone among themselves, the staircase is rolled back to
the last compatible point and the candidates are mounted. The tail anchor is always the last
mounted value, never the last read one. This is the protection against the +1 ratchet.

#### Noise tolerance (`_legal_step`, `NOISE_BACK_WH`)
A step back of less than 50 Wh is read noise and confirms the tail anchor. One function decides
legality for the staircase, the candidates and the rollback point alike.
- **Why 50:** noise reaches up to 40 Wh (about 8 % of all steps); the smallest real misread is one
  `Z` digit, 100 Wh. With a tolerance of 100 Wh the kipp rule no longer sees "one `Z` digit too
  high" (Tesseract dropped to 41/53).
- **Accepted:** the tail anchor keeps the highest value, an upward bias of up to 40 Wh (isotonic
  regression: Backlog).

#### Step limit and plausibility from `MAX_POWER_W`
Step limit per frame `ceil(MAX_POWER_W × max(elapsed_min, 1) / 60)` Wh (10 kW → 167 Wh per minute);
plausibility between two entries `MAX_POWER_W × elapsed_min / 60`. One constant, raised for a
wallbox or heat pump.

#### Empty `Z` at the boundary: one level of reconstruction
If `Z` cannot be read in the boundary frame, the `d6` of that frame is compared with the last tail
anchor: same `d6` → `Z` of the anchor; `d6` + 1 → `Z` = 0; otherwise no entry, the gap stays visible.
Never more than one level.

#### The newest entry may be revised
The ring buffer spans two windows, so the next run can refute a spike at the boundary. It changes
only `value_raw` and `note` (`value_revised`); `foto.jpg` and `image_hash` never change. The git
history is the audit trail.

#### Git carries the integrity
No hash chain. `image_hash` is the fixed link between an entry and its photo.

## Interface

### Dashboard
Flask on port 5000 in the local network, without a login. Access from outside goes through a VPN
into the home network (e.g. WireGuard on the router), never by exposing the port (Backlog → Decided,
not built). `GET /` (`index.html`, Chart.js), `GET
/api/data/absolute`, `/api/data/implausible`, `/api/data/stats`, and `GET /photo/<entry>`, the
`foto.jpg` of one entry folder; the browser may keep it for a year, because a stored photo never
changes. The page loads all entries and
navigates in the browser. The total in the header is `value_raw` in kWh with one decimal. The API
requests bypass the browser cache. The settings and the template are loaded at start (restart:
Runbook); `static/` is read on every request.

- **Window:** a length and an end, or live (the end follows the running quarter hour). Quick picks
  (`DASHBOARD_SPANS_H`), zoom out (double length), ◀ ▶ (half a length), selecting a range in the
  chart (`static/drag_zoom.js`), and From/To. Window ends are quarter hours, the shortest window
  is 1 h. Below 600 px the quick picks, zoom out and From/To fold away behind a button that shows
  the window, folded on every page load: on a phone they take half the screen, and dragging in the
  chart does the same.
- **Average power instead of energy per interval** (`static/power.js`): each interval between two
  plausible entries is drawn as its average power over the whole interval, as a step line. A
  missing entry gives one longer step with the right average instead of a spike with twice the
  energy. A step longer than the shown resolution is dashed. Average power stays comparable when
  long windows (more than 400 quarter hours) are averaged per bucket of local calendar time:
  energy ÷ covered time, with intervals split at bucket boundaries, never an average of averages.
- **Time axis without a date adapter** (`static/time_axis.js`): a linear axis in ms with ticks on
  round local times. Days and months are counted on the calendar, because a day with a clock
  change has 23 or 25 hours.
- **Tapping an interval** opens a panel below the chart; `drag_zoom.js` decides tap or drag, so a
  drag never opens it. At 15-minute resolution it shows the photos of the two entries that bound
  the interval, with their readings, to check a value against the meter; the photos load only
  then. A bucket of an averaged view offers to zoom in instead, because its bounds need not be
  entries.
- **Live** reloads the data one minute after every quarter hour, when consolidate has written;
  in between the window only follows the clock.

The API reads each `entry.json` once and keeps it in memory; only the newest two entries are read
again on every request. This is safe because consolidate rewrites only the newest entry (see "The
newest entry may be revised"); the second one covers a request that falls between writing an entry
and correcting the one before. A restart empties the cache.

### Logs
Log times are UTC (`logging.Formatter.converter = time.gmtime`), matching the `Z` in the
timestamps. tick logs one short line per frame with every read and the anchor shift
(`d1=0.00/100 … Z=4.23/100 anchor dx=…`).
