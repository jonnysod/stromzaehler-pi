# stromzaehler-pi

A Raspberry Pi photographs a mechanical electricity meter and reads its digits, either with the digit models of [AI-on-the-edge-device](https://github.com/jomjol/AI-on-the-edge-device) or with Tesseract OCR (`READER` in `config.py`). Every quarter hour it stores the reading as a Wh integer, together with the photo as evidence, in a (private) data repo. A local dashboard shows consumption.

> **Status:** calibration in progress.

## How it works

```
every minute    tick.py         photo → read 7 digits → frame into ring buffer
every 15 min    consolidate.py  ring buffer → reading → entry.json + photo → git push
```

Instead of relying on a single photo, `consolidate.py` evaluates the **sequence** of recent frames. That way, rolling digits caught mid-transition and occasional misreads don't corrupt the value. Git provides integrity, and each photo is anchored in its entry by its SHA-256 hash.

## Files

| File | Purpose |
|---|---|
| `boxen.py` | Digit box calibration (`BOXES`, `REF_ANCHOR`), locating the meter per photo, readers (jomjol, Tesseract) |
| `models/` | jomjol digit models (third party, own licence, see below) |
| `tick.py` | Per-minute collector |
| `consolidate.py` | Quarter-hour evaluation and commit |
| `dashboard.py`, `templates/index.html` | Flask dashboard |
| `boxen_test.py` | Calibration helper |
| `boxen_anchor.py` | Prints `BOXES` + `REF_ANCHOR` moved onto a given photo |
| `config.example.py` | Template for `config.py` |

## Setup

Requires a Raspberry Pi with a Camera Module 3 NoIR and an IR LED on GPIO 17.

```bash
sudo apt install git imagemagick tesseract-ocr python3-flask python3-rpi.gpio python3-numpy python3-venv
cp config.example.py config.py   # set paths and initial reading
```

The jomjol reader needs `ai-edge-litert` (TFLite runtime). Debian 13 doesn't allow pip in the system Python, so it goes into a venv that also sees the apt packages:

```bash
python3 -m venv --system-site-packages ~/venv-litert
~/venv-litert/bin/pip install ai-edge-litert
```

Crontab (with the jomjol reader, cron and the dashboard service use the venv Python):

```
1-14,16-29,31-44,46-59 * * * *  ~/venv-litert/bin/python ~/stromzaehler-pi/tick.py
0,15,30,45             * * * *  ~/venv-litert/bin/python ~/stromzaehler-pi/consolidate.py
```

Dashboard: run `python3 dashboard.py`, then open `http://<pi>:5000`.

## Calibration

```bash
python3 boxen_test.py photo.jpg --ocr
```

This produces an overlay image and a contact sheet. Adjust `BOXES` in `boxen.py` until every digit sits centered in its box.

The camera may shift a little over time. Every photo therefore locates the meter itself (top/bottom edge of the digit band and the left edge of the white frame around the tenths digit) and moves `BOXES` by the difference to `REF_ANCHOR`, the anchor of the photo `BOXES` were calibrated on. Photos where the meter can't be located are skipped. To calibrate on a new reference photo:

```bash
python3 boxen_test.py photo.jpg --ocr --no-anchor-calculation   # adjust BOXES unmoved
python3 boxen_anchor.py photo.jpg --anchor-only                 # matching REF_ANCHOR
```

`python3 boxen_anchor.py photo.jpg` prints the current `BOXES` moved onto that photo, together with its `REF_ANCHOR` (paste both).

Once the boxes sit right, `python3 measure_levels.py photo.jpg` measures the brightness range per box and suggests a fixed `level` for each entry.

## Test bench

`replay_consolidate.py` replays one consolidate run from a series of per-minute photos, `eval_series.py` replays all of them against hand readings. Both take `--reader jomjol|tesseract` and cache the reads per reader.

## Third-party models and licence

The files in `models/` are taken unchanged from [AI-on-the-edge-device](https://github.com/jomjol/AI-on-the-edge-device) by jomjol and contributors (source, version and checksums in [`models/README.md`](models/README.md)). They are **not** covered by this project's own terms but by their own licence, included unchanged as [`models/Licence.md`](models/Licence.md): free for private, non-commercial use, modification and distribution; commercial use requires a separate licence from the rights holder. This project uses them privately. For any commercial use, remove `models/` and train own models.

## Built with Claude

This project is developed in collaboration with [Claude](https://claude.ai) (Anthropic). Concept, algorithm and code are discussed and written together; decisions and testing on the real meter are mine.
