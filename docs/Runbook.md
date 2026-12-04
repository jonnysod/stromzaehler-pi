# stromzaehler-pi – Runbook

Commands and project-specific know-how for the Mac and the Pi. The reasons behind the system are
in `Architecture.md`; this file only says how to do things.

## Working directories

| Where | Path |
|---|---|
| Mac, code | `~/dev/stromzaehler-pi` |
| Mac, test data (no repo) | `~/dev/stromzaehler-testdaten/` |
| Pi, code | `/home/jonny/stromzaehler-pi` |
| Pi, data repo | `/home/jonny/stromzaehler-daten` |
| Pi, Python for all meter scripts | `/home/jonny/venv-litert/bin/python` |

Code moves Mac → GitHub → Pi: commit and push on the Mac, `git pull` on the Pi.

Test data on the Mac:
- `serie-20261115/`: 3669 photos, one per minute (15–18 Nov 2026), `referenz.csv` with 71 hand
  readings (local time), `cache/` (reads per reader), `auswertung/`.
- `kalib-20261201/`: 30 photos every 5 minutes (2026-12-01, camera at rest, includes a `d6` carry).
- `kalib_20261201.jpg`, `kalib40.jpg`: single photos; the anchor fails on `kalib40.jpg`.

Copy photos for a check into the test data with `scp`. Don't upload them into a chat: the upload may
recompress them.

## Pi setup

- Debian 13, hostname `stromzaehler`, user `jonny` (not `pi`), locale `en_US.UTF-8`, editor `vi`.
  SSH key `ed25519`, registered at GitHub (user `jonnysod`) as an authentication key.
- Packages:
  ```bash
  sudo apt install git imagemagick tesseract-ocr python3-flask python3-rpi.gpio python3-numpy python3-venv
  ```
  `tesseract-ocr` is only needed for the Tesseract reader.
- venv for the jomjol reader. Debian 13 blocks pip in the system Python, and `boxen.py` (and with it
  `tick`, `consolidate`) needs the venv. `--system-site-packages` keeps `RPi.GPIO` from apt visible.
  A pip warning about `types-seaborn` is harmless.
  ```bash
  python3 -m venv --system-site-packages ~/venv-litert
  ~/venv-litert/bin/pip install ai-edge-litert
  ```
- `config.py`: copy from `config.example.py` and set `INITIAL_VALUE` / `INITIAL_VALUE_TIMESTAMP`
  to a hand reading. When constants change, recreate it from `config.example.py`; it does not have
  to stay backward compatible. Cron reads it every minute: prepare the new file next to it, carry
  over every deviation `diff` shows, then swap it with `mv`.
  ```bash
  cp config.example.py config.py
  ```

## Cron and logs

```
1-14,16-29,31-44,46-59 * * * *  /home/jonny/venv-litert/bin/python /home/jonny/stromzaehler-pi/tick.py 2>&1 | logger -t stromzaehler-tick
0,15,30,45             * * * *  /home/jonny/venv-litert/bin/python /home/jonny/stromzaehler-pi/consolidate.py 2>&1 | logger -t stromzaehler-consolidate
```

```bash
journalctl -t stromzaehler-tick -t stromzaehler-consolidate -f
```

Log times are UTC.

## Dashboard

systemd service `stromzaehler-dashboard`, running with the **system Python** (`python3-flask`; it
does not import `boxen.py`). Open `http://<pi>:5000`. Restart after any change to the code,
`config.py` or `templates/`, and after editing entries in the data repo by hand (the dashboard caches
them). Files in `static/` are read on every request; reloading the page is enough:

```bash
sudo systemctl restart stromzaehler-dashboard
```

## Photos

A photo with exactly tick's settings (both LEDs, lens position, resolution):

```bash
cd ~/stromzaehler-pi && ~/venv-litert/bin/python -c "from tick import _take_photo; _take_photo('/home/jonny/kalib.jpg')"
```

Test series: run `foto_serie.py` from cron once per minute; it uses the same capture as tick and
names photos by UTC timestamp.

Sharpness of a region (higher is sharper; `convert` on the Pi, `magick` on the Mac):

```bash
convert photo.jpg -colorspace Gray -crop WxH+X+Y +repage -define convolve:bias=50% \
  -morphology Convolve Laplacian:0 -format "%[fx:round(standard_deviation*10000)]" info:
```

## Calibration

Only needed when the anchor fails or the optics change (new position, new lens).

```bash
python3 boxen_test.py photo.jpg --ocr                           # boxes moved by the anchor, as in production
python3 boxen_test.py photo.jpg --ocr --no-anchor-calculation   # adjust BOXES unmoved
python3 boxen_anchor.py photo.jpg --anchor-only                 # REF_ANCHOR of a new reference photo
python3 boxen_anchor.py photo.jpg                               # current BOXES moved onto this photo, with its REF_ANCHOR
```

For a new reference photo: adjust `BOXES` unmoved until every digit sits centred and complete in its
box, then paste the matching `REF_ANCHOR`. The `--ocr` sheet shows Tesseract reads; check jomjol on
the test bench.

`DEBUG_BOX_CROPS = True` writes 7 TIFF crops per frame. Use it only while calibrating (SD card wear),
and see Backlog → Known defects about retention.

## Test bench

Every change in the reading or value path is measured here before it goes to the Pi.

```bash
cd ~/dev/stromzaehler-pi
python3 eval_series.py ~/dev/stromzaehler-testdaten/serie-20261115 --reader jomjol --chained
python3 replay_consolidate.py ~/dev/stromzaehler-testdaten/serie-20261115 --at '2026-11-16 04:00' --reader jomjol
```

- `eval_series.py` replays every reference time and counts correct values, immediately and after the
  next run's correction. `--chained` runs `compute_value` every 15 minutes over the whole series,
  like cron, each run correcting the entry before it. `--details`: one line per reference time.
- `replay_consolidate.py` shows one run with a trace per frame (case A, case B, kipp). `--at` is
  local time (or `last`); `--verbose` adds the consolidate logs.
- Parameters can be tried without reading again (`--gate-min-conf`, `--kipp-after`,
  `--max-power-w`): the jomjol cache keeps the raw model outputs, and the gate is applied when the
  frames are built. The cache key contains the reader and the anchor version.
- `referenz.csv` uses local time. In an environment running in UTC (such as a Claude session VM),
  prefix `TZ=Europe/Berlin`.

## Claude sessions

- Claude cannot push from a session (no SSH to GitHub): Claude commits locally on the Mac, Jonny
  pushes. Commit author is `jonnysod`.
- git in a session needs permission to delete files in the repo folder. Without it, git leaves
  `.lock` files in `.git`, and the next git command fails with "File exists".
- The session VM can run almost everything with its own venv (`read_boxes` with jomjol,
  `compute_value`, both test bench scripts, even `tick()` with a GPIO stub and copied photos). Only
  the camera and GPIO need the Pi.

## Done once, do not repeat

- 2026-12-01: data repo `stromzaehler-daten` deleted on GitHub and recreated (private); its history
  starts with `chore: start production data`. Old ring buffer, raw frames and `debug_crops/`
  removed.
- Data repo `.gitignore`: `tick.lock`, `tick_state.json`, `boundary.jpg`, `raw_frames.jsonl*`,
  `debug_crops/`.
- Journal made persistent: `sudo mkdir -p /var/log/journal`.
- venv recreated with `--system-site-packages`.

## Diagnosis rule of thumb

| Symptom | Layer |
|---|---|
| `AnchorError`, no frame for a minute | camera moved, or the band edge was not found → `anchor dx/dy` in the tick log; Calibration |
| `ModuleNotFoundError` for `numpy` or `ai_edge_litert` | script ran with the system Python instead of the venv |
| `ModuleNotFoundError: RPi` in the venv | venv created without `--system-site-packages` |
| `ImportError` from `config` | `config.py` older than `config.example.py` → recreate it |
| Dashboard shows old data or an old layout | service not restarted after a change to the code, `config.py` or `templates/`, or after editing the data repo by hand (entries are cached); otherwise reload the page |
| No entry at a quarter hour | `Z` unreadable and no reconstruction possible (the gap is intended), or a failed photo → `journalctl -t stromzaehler-consolidate` |
| ssh "Operation timed out" | Pi hangs → Backlog, Known defects |
| git fails with "File exists" on a `.lock` | a Claude session ran git without delete permission → remove the stale `.git/*.lock` |

## Pitfalls

- Camera Module 3: `--lens-position` above about 15 is capped without a warning.
- ImageMagick 7 on the Mac (`magick`), 6 on the Pi (`convert`); `boxen.py` picks the binary
  (`MAGICK`).
- Debian 13: no pip in the system Python; use the venv.
