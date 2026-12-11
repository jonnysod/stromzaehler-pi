# stromzaehler-pi

A Raspberry Pi photographs a mechanical electricity meter and reads its digits, either with the digit models of [AI-on-the-edge-device](https://github.com/jomjol/AI-on-the-edge-device) or with Tesseract OCR (`READER` in `defaults.py`). Every quarter hour it stores the reading as a Wh integer, together with the photo as evidence, in a (private) data repo. A local dashboard shows consumption.

## How it works

```
every minute    tick.py         photo → read 7 digits → frame into ring buffer
every 15 min    consolidate.py  ring buffer → reading → entry.json + photo → git push
```

Instead of relying on a single photo, `consolidate.py` evaluates the **sequence** of recent frames. That way, rolling digits caught mid-transition and occasional misreads don't corrupt the value. Git provides integrity, and each photo is anchored in its entry by its SHA-256 hash.

## Documentation

| File | Content |
|---|---|
| [`docs/Status.md`](docs/Status.md) | what runs on the Pi, what is next |
| [`docs/Architecture.md`](docs/Architecture.md) | hardware, data model, design decisions and their reasons |
| [`docs/Backlog.md`](docs/Backlog.md) | open plans, known defects, decided but not built, ideas |
| [`docs/Runbook.md`](docs/Runbook.md) | setup, cron, calibration, test bench, diagnosis |

## Third-party models and licence

The files in `models/` are taken unchanged from [AI-on-the-edge-device](https://github.com/jomjol/AI-on-the-edge-device) by jomjol and contributors (source, version and checksums in [`models/README.md`](models/README.md)). They are **not** covered by this project's own terms but by their own licence, included unchanged as [`models/Licence.md`](models/Licence.md): free for private, non-commercial use, modification and distribution; commercial use requires a separate licence from the rights holder. This project uses them privately. For any commercial use, remove `models/` and train own models.

## Built with Claude

This project is developed in collaboration with [Claude](https://claude.ai) (Anthropic). Concept, algorithm and code are discussed and written together; decisions and testing on the real meter are mine.
