#!/usr/bin/env python3
"""
Replay ONE consolidate run from the photo series: build the ring buffer as it
would have looked at a given moment, run compute_value on it, show what the
staircase did per frame, and compare with the reading on the boundary photo.

Pipeline:
  photos  ->  read (--reader jomjol | tesseract)  ->  frames
          ->  ring buffer at --at  ->  compute_value  ->  per-frame trace + result

Two readers, default READER from config.py:
  jomjol    - one crop per box through the dig-cont model; the cache keeps the
              raw model outputs, the gate (Tor 1) is applied when the frames
              are built, so --gate-min-conf needs no re-reading
  tesseract - multi-crop + rule v1 (or the live read with --multi-crop-off)
Both end up in the same frame format as tick.py writes it.

Photos are given as paths: usually the series directory; files and glob
patterns (quoted or unquoted) work too. File names must be the UTC
timestamps written by foto_serie.py, e.g. 20261115T214052Z.jpg.

--at (required) picks the consolidate moment: 'YYYY-MM-DD HH:MM' in local
time makes the last photo up to and including that minute the boundary
frame; '--at last' takes the last photo given. Like the live ring buffer,
the run uses the
last --buffer-size photos up to the boundary frame (default RING_BUFFER_SIZE;
larger values are allowed for experiments, with a note). Without --expected
the boundary photo is opened so you can read the meter value from it.

Reading is expensive and cached per photo in <photo dir>/cache/; only photos
not yet in the cache are read, in parallel. The reader is part of the cache
key. Tesseract: the cache keeps ALL crop variants per box (raw reads); the
selection rule (today: select_max_conf, rule v1) is applied afterwards, when
the frames are built, so selection rules can be compared without reading
again. Its key covers BOXES, REF_ANCHOR, ANCHOR_VERSION, PAD, PSM and the
variant settings. jomjol: per box the raw model outputs of one crop; its key
covers BOXES, REF_ANCHOR, ANCHOR_VERSION, the model files and
JOMJOL_INPUT_VERSION. A change there re-reads automatically.

Like production, every photo's boxes are moved onto it via its anchor
(locate_boxes), so a camera that shifted during the series is followed.
A photo whose anchor isn't found counts as read empty (all boxes ''), as tick
would skip it; it is reported while reading. --no-anchor-calculation reads
BOXES unmoved (separate cache).

Examples:
  python3 replay_consolidate.py ~/dev/stromzaehler-testdaten/serie-20261115 \\
      --at '2026-11-15 22:58' --buffer-size 15 --expected 0536682
  python3 replay_consolidate.py <series dir> --at '2026-11-17 18:15' \\
      --reader tesseract --multi-crop-off --kipp-relative-confidence off \\
      --gate-min-conf 50
  python3 replay_consolidate.py <series dir> --at last --buffer-size 5000 \\
      --no-open    # read every photo once to fill the cache
"""
import argparse
import glob
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone

from boxen import (ANCHOR_VERSION, BOXES, JOMJOL_INPUT_VERSION, PAD, PSM, READERS,
                   REF_ANCHOR, AnchorError, _repo_path, jomjol_infer, jomjol_read,
                   locate_boxes, ocr_tif, process_box, read_box_variants,
                   select_max_conf, tesseract_read, TMP)
from config import (GATE_MIN_CONF, JOMJOL_CLASS11_MODEL, JOMJOL_MODEL, READER,
                    RING_BUFFER_SIZE)
from consolidate import _frame_tail_value, compute_value

NAME_FMT = "%Y%m%dT%H%M%SZ"        # photo file name (foto_serie.py), UTC
FRAME_T_FMT = "%Y-%m-%dT%H:%M:%SZ"  # frame "t" as written by tick.py
CACHE_SAVE_EVERY = 50              # persist progress in case a long run aborts
GLOB_CHARS = set("*?[")

# Per-frame trace markers (one column per --kipp-relative-confidence variant)
MARK = {
    "mounted": "✓",    # mounted normally, part of the final staircase
    "kipped_in": "↑",  # was a contradiction, mounted by a kipp, part of the final staircase
    "discarded": "✗",  # was mounted, thrown away by a kipp
    "rejected": "·",   # contradiction that never got mounted
    "skipped": " ",    # failed gate 1 (empty / too unsure)
}
MARK_LEGEND = (f"{MARK['mounted']} mounted  {MARK['kipped_in']} mounted by kipp  "
               f"{MARK['discarded']} discarded by kipp  {MARK['rejected']} contradiction, "
               f"not mounted  (blank) skipped at gate 1")


# ---------------------------------------------------------------------------
# Photos
# ---------------------------------------------------------------------------

def _is_series_photo(path):
    try:
        datetime.strptime(os.path.splitext(os.path.basename(path))[0], NAME_FMT)
        return path.lower().endswith(".jpg")
    except ValueError:
        return False


def collect_photos(args):
    """Files, directories or glob patterns -> sorted, unique series photos."""
    paths = []
    for arg in args:
        arg = os.path.expanduser(arg)
        if GLOB_CHARS & set(arg):
            paths += glob.glob(arg) or glob.glob(arg + ".jpg")
        elif os.path.isdir(arg):
            paths += glob.glob(os.path.join(arg, "*.jpg"))
        else:
            paths.append(arg)
    return sorted({os.path.abspath(p) for p in paths
                   if os.path.isfile(p) and _is_series_photo(p)},
                  key=os.path.basename)


def _utc(name):
    """UTC file name -> aware UTC datetime."""
    return datetime.strptime(os.path.splitext(name)[0], NAME_FMT).replace(tzinfo=timezone.utc)


def parse_at(text):
    """'YYYY-MM-DD HH:MM' in local time -> aware UTC datetime at the END of
    that minute (exclusive), so photos taken during the minute are included."""
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            local = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    else:
        raise ValueError(f"--at must be 'last' or look like '2026-11-15 22:58', got {text!r}")
    return (local.astimezone() + timedelta(minutes=1)).astimezone(timezone.utc)


def _local(name):
    """UTC file name -> local wall-clock time (system time zone), HH:MM:SS."""
    return _utc(name).astimezone().strftime("%H:%M:%S")


def open_photo(path):
    opener = "open" if sys.platform == "darwin" else shutil.which("xdg-open")
    if opener:
        subprocess.run([opener, path], check=False)


# ---------------------------------------------------------------------------
# Reading (expensive, cached, parallel)
# ---------------------------------------------------------------------------

def _read_photo(job):
    """Read one photo -> raw reads per box, as cached:
      tesseract: {box: [[side, cut, char, conf], ...]} (raw variants).
                 Multi-crop: all variants from read_box_variants. Live read:
                 one variant ('full', 0), so both modes share one format.
      jomjol:    {box: raw model outputs (boxen.jomjol_infer)}, None per box
                 when the photo has no anchor.
    Top-level so ProcessPoolExecutor can pickle it.
    """
    path, reader, multi, step, steps, anchor = job
    name = os.path.basename(path)
    boxes = BOXES
    if anchor:
        try:
            boxes, _anchor = locate_boxes(path)
        except AnchorError as e:
            print(f"  {name}: no anchor ({e}) -> read as empty", file=sys.stderr)
            if reader == "jomjol":
                return name, {b["name"]: None for b in BOXES}
            return name, {b["name"]: [["full", 0, "", 0]] for b in BOXES}
    if reader == "jomjol":
        return name, jomjol_infer(path, boxes)
    if multi:
        variants = {
            b["name"]: [list(v) for v in read_box_variants(path, b, step=step, steps=steps)]
            for b in boxes
        }
    else:
        # Live read (one crop per box), kept as raw (char, conf) so the cache
        # format stays the same as before the reader switch.
        variants = {}
        with tempfile.TemporaryDirectory(dir=TMP) as tmp_dir:
            for b in boxes:
                c, k = ocr_tif(process_box(path, b, tmp_dir), b.get("psm", PSM))
                variants[b["name"]] = [["full", 0, c, k]]
    return name, variants


def _file_sha256(path):
    with open(_repo_path(path), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _cache_path(photo_dir, reader, multi, step, steps, anchor):
    """Cache file for this reader and its settings. The Tesseract key is the
    same as before the reader switch, so existing caches stay valid."""
    anchor_key = {"version": ANCHOR_VERSION, "ref": REF_ANCHOR} if anchor else None
    if reader == "jomjol":
        key = json.dumps(
            {"reader": "jomjol", "boxes": BOXES, "anchor": anchor_key,
             "input": JOMJOL_INPUT_VERSION,
             "models": [_file_sha256(m) for m in (JOMJOL_MODEL, JOMJOL_CLASS11_MODEL) if m]},
            sort_keys=True,
        )
        digest = hashlib.sha256(key.encode()).hexdigest()[:10]
        return os.path.join(photo_dir, "cache", f"jomjol_{digest}.json")
    key = json.dumps(
        {"boxes": BOXES, "pad": PAD, "psm": PSM,
         "multi": multi, "step": step, "steps": steps,
         "anchor": anchor_key},
        sort_keys=True,
    )
    digest = hashlib.sha256(key.encode()).hexdigest()[:10]
    mode = "multi" if multi else "single"
    return os.path.join(photo_dir, "cache", f"variants_{mode}_{digest}.json")


def _save_cache(path, cache):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cache, f)
    os.replace(tmp, path)


def load_reads(photos, cache_file, reader, multi, step, steps, anchor, jobs):
    """{photo name: raw reads per box (see _read_photo)} for all photos;
    missing ones are read."""
    cache = {}
    if os.path.exists(cache_file):
        with open(cache_file) as f:
            cache = json.load(f)

    missing = [p for p in photos if os.path.basename(p) not in cache]
    if missing:
        how = reader if reader == "jomjol" else ("multi-crop" if multi else "live read")
        print(f"Reading {len(missing)} photos with {jobs} processes "
              f"({how}) ...", file=sys.stderr)
        job_list = [(p, reader, multi, step, steps, anchor) for p in missing]
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            for n, (name, reads) in enumerate(ex.map(_read_photo, job_list), 1):
                cache[name] = reads
                if n % CACHE_SAVE_EVERY == 0:
                    _save_cache(cache_file, cache)
                    print(f"  {n}/{len(missing)}", file=sys.stderr)
        _save_cache(cache_file, cache)
    return cache


_PSM = {b["name"]: b.get("psm", PSM) for b in BOXES}


def select_reads(cache, names, reader, gate_min_conf=None, select=select_max_conf):
    """Cached raw reads -> {name: {box: {"value", "conf", "raw"}}}, the read
    format of boxen.read_boxes.
      tesseract: apply the selection rule to the variants, then tesseract_read
      jomjol:    jomjol_read with gate_min_conf (None = GATE_MIN_CONF["jomjol"])
    """
    if reader == "jomjol":
        empty = {"value": None, "conf": 0, "raw": {}}
        return {n: {box: jomjol_read(raw, gate_min_conf) if raw else dict(empty)
                    for box, raw in cache[n].items()}
                for n in names}
    return {n: {box: tesseract_read(*select(variants), _PSM.get(box, PSM))
                for box, variants in cache[n].items()}
            for n in names}


def to_frames(photos, reads, reader):
    """Photos (time-ordered) + reads -> frames in the format of tick.py."""
    frames = []
    for p in photos:
        name = os.path.basename(p)
        ts = datetime.strptime(os.path.splitext(name)[0], NAME_FMT)
        frames.append({"t": ts.strftime(FRAME_T_FMT), "reader": reader,
                       "reads": reads[name]})
    return frames


# ---------------------------------------------------------------------------
# Trace -> per-frame markers
# ---------------------------------------------------------------------------

def frame_marks(result, n_frames):
    """Per frame: (marker, [kipp events]) from compute_value's trace.

    The marker is the frame's FINAL state after the whole walk, not its
    state at the time it was read.
    """
    mounted = {idx for idx, _ in result.mounted}
    discarded, kipped_in, step_of, kipps = set(), set(), {}, {}
    for e in result.trace:
        if e["step"] == "kipp":
            discarded.update(e["discarded"])
            kipped_in.update(e["mounted"])
            kipps.setdefault(e["idx"], []).append(e)
        else:
            step_of[e["idx"]] = e["step"]

    marks = []
    for idx in range(n_frames):
        if idx in mounted:
            m = MARK["kipped_in"] if idx in kipped_in else MARK["mounted"]
        elif idx in discarded:
            m = MARK["discarded"]
        elif step_of.get(idx) == "B":
            m = MARK["rejected"]
        else:
            m = MARK["skipped"]
        marks.append((m, kipps.get(idx, [])))
    return marks


def tail_read(frame, tail_names):
    """Tail value in Wh this frame read, e.g. '8240'; '-' if a tail box is
    not recognized."""
    wh, _conf = _frame_tail_value(frame, tail_names)
    return "-" if wh is None else str(wh)


def read_text(read):
    """One box read for the table, e.g. '7.31( 96)'; '   ?( 12)' if not recognized.
    Two decimals, so 9.99 doesn't show as 10.0."""
    v = "   ?" if read["value"] is None else f"{read['value']:4.2f}"
    return f"{v}({read['conf']:>3})"


def _kipp_text(e, names):
    gone = e["discarded"]
    if not gone:
        span = "nothing"
    elif len(gone) == 1:
        span = _local(names[gone[0]])
    else:
        span = f"{_local(names[gone[0]])}-{_local(names[gone[-1]])}"
    why = ", whole history (wrong seed)" if e["wrong_seed"] else ""
    return f"KIPP: discards {len(gone)} frame(s) {span}{why}"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(
        description="Replay one consolidate run from the photo series.",
        epilog=f"Markers (final state per frame and rule): {MARK_LEGEND}")
    p.add_argument("photos", nargs="+",
                   help="series directory, photo files or glob patterns (UTC names)")
    p.add_argument("--at", required=True,
                   help="consolidate moment: 'YYYY-MM-DD HH:MM' in LOCAL time "
                        "(boundary frame = last photo up to that minute), or 'last' "
                        "(boundary frame = last photo given)")
    p.add_argument("--buffer-size", type=int, default=RING_BUFFER_SIZE,
                   help=f"ring buffer size: use the last N photos up to the boundary frame "
                        f"(default {RING_BUFFER_SIZE} = production)")
    p.add_argument("--expected", default=None,
                   help="meter reading on the last photo, 7 digits, e.g. 0536682; "
                        "without it the last photo is opened")
    p.add_argument("--no-open", action="store_true", help="never open the last photo")
    p.add_argument("--reader", choices=READERS, default=READER,
                   help=f"how the digits are read (default: config.py, {READER})")
    p.add_argument("--multi-crop-off", action="store_true",
                   help="tesseract: live read (one crop per box) instead of multi-crop + rule v1")
    p.add_argument("--crop-step-px", type=int, default=10,
                   help="multi-crop: px trimmed more per variant (default 10)")
    p.add_argument("--crop-variants", type=int, default=10,
                   help="multi-crop: variants per side incl. untrimmed (default 10)")
    p.add_argument("--no-anchor-calculation", action="store_true",
                   help="read BOXES unmoved instead of moving them onto each photo via its anchor")
    p.add_argument("--jobs", type=int, default=os.cpu_count(),
                   help="parallel processes for reading (default: all cores)")
    p.add_argument("--kipp-relative-confidence", choices=["off", "on", "both"], default="both",
                   help="contradicting reads must be at least as sure as what a kipp "
                        "discards; 'both' runs and compares both rules (default: both)")
    p.add_argument("--gate-min-conf", "--kipp-min-confidence", type=int, default=None,
                   dest="gate_min_conf",
                   help="gate 1: minimum confidence for a read to count "
                        "(default: GATE_MIN_CONF[reader] from config.py)")
    p.add_argument("--kipp-after", type=int, default=None,
                   help="number of agreeing contradicting reads needed to kipp (default: config.py)")
    p.add_argument("--max-power-w", type=int, default=None,
                   help="override the step limit (default: config.py)")
    p.add_argument("--verbose", action="store_true", help="show consolidate logs")
    a = p.parse_args()

    if a.expected is not None and (len(a.expected) != 7 or not a.expected.isdigit()):
        p.error("--expected needs exactly 7 digits, e.g. 0536682")
    if not a.verbose:
        logging.getLogger("consolidate").setLevel(logging.WARNING)

    photos = collect_photos(a.photos)
    if not photos:
        p.error("no series photos found (names like 20261115T214052Z.jpg)")
    dirs = {os.path.dirname(x) for x in photos}
    if len(dirs) > 1:
        p.error(f"photos from more than one directory: {sorted(dirs)}")
    at_last = a.at.strip().lower() == "last"
    if not at_last:
        try:
            cutoff = parse_at(a.at)
        except ValueError as e:
            p.error(str(e))
        photos = [x for x in photos if _utc(os.path.basename(x)) < cutoff]
        if not photos:
            p.error(f"no photo up to {a.at} (local time)")
    if a.buffer_size < 1:
        p.error("--buffer-size must be at least 1")
    photos = photos[-a.buffer_size:]
    names = [os.path.basename(x) for x in photos]
    last = photos[-1]

    multi = not a.multi_crop_off
    anchor = not a.no_anchor_calculation
    cache_file = _cache_path(dirs.pop(), a.reader, multi, a.crop_step_px,
                             a.crop_variants, anchor)
    cache = load_reads(photos, cache_file, a.reader, multi, a.crop_step_px,
                       a.crop_variants, anchor, a.jobs)
    reads = select_reads(cache, names, a.reader, a.gate_min_conf)
    frames = to_frames(photos, reads, a.reader)

    overrides = {k: v for k, v in (("gate_min_conf", a.gate_min_conf),
                                   ("kipp_after", a.kipp_after),
                                   ("max_power_w", a.max_power_w)) if v is not None}
    variants = {"off": [False], "on": [True], "both": [False, True]}[a.kipp_relative_confidence]
    results = {h: compute_value(frames, relative_confidence=h, **overrides) for h in variants}
    marks = {h: frame_marks(r, len(frames)) for h, r in results.items()}
    label = {False: "off", True: "on"}

    # ── per-frame table ────────────────────────────────────────────────
    if not at_last:
        gap_min = (parse_at(a.at) - timedelta(minutes=1) - _utc(names[-1]).replace(second=0)).total_seconds() / 60
        if gap_min >= 2:
            print(f"note: last photo up to {a.at} is from {_local(names[-1])} "
                  f"({gap_min:.0f} min earlier) - gap in the series?")
    if a.buffer_size > RING_BUFFER_SIZE:
        print(f"note: --buffer-size {a.buffer_size} > RING_BUFFER_SIZE {RING_BUFFER_SIZE}, "
              f"not like production")
    how = "jomjol" if a.reader == "jomjol" else (
        "tesseract, " + ("multi-crop" if multi else "live read"))
    gate = GATE_MIN_CONF[a.reader] if a.gate_min_conf is None else a.gate_min_conf
    print(f"{len(frames)} frames, {_local(names[0])} ... {_local(names[-1])} local time  "
          f"({how}, {'boxes via anchor' if anchor else 'BOXES unmoved'}, "
          f"gate {gate})")
    # One column per rule: tail value (Wh) this frame read + its final marker.
    col_w = {h: len(str(10 ** (len(results[h].tail_names) + 2))) + 2 for h in variants}
    head = "  ".join(f"{label[h]:<{col_w[h]}}" for h in variants)
    print(f"{'photo (UTC)':<21} {'local':<8}  "
          + " ".join(f"{n:<9}" for n in reads[names[0]]) + f"  {head}")
    for i, name in enumerate(names):
        row = " ".join(read_text(r) for r in reads[name].values())
        cols = "  ".join(
            f"{tail_read(frames[i], results[h].tail_names):>{col_w[h] - 2}} "
            f"{marks[h][i][0]}"
            for h in variants)
        notes = []
        for h in variants:
            for e in marks[h][i][1]:
                tag = f"[{label[h]}] " if len(variants) > 1 else ""
                notes.append(f"↺ {tag}{_kipp_text(e, names)}")
        print(f"{name:<21} {_local(name):<8}  {row}  {cols}  {'  '.join(notes)}".rstrip())
    print(f"Markers (final state): {MARK_LEGEND}")

    # ── result ─────────────────────────────────────────────────────────
    print(f"\nLast photo (boundary frame): {last}")
    all_ok = True
    for h, r in results.items():
        # 7 meter digits (to 100 Wh, rounded down) to compare with --expected
        value = f"{r.wh // 100:07d}" if r.wh is not None else None
        verdict = ""
        if a.expected:
            ok = value == a.expected
            all_ok &= ok
            verdict = f"{'✓' if ok else '✗'} (expected {a.expected})"
        wh = f" ({r.wh} Wh)" if r.wh is not None else ""
        print(f"rel. conf {label[h]:<3}: {value or '-'}{wh} {verdict}"
              f"  note={r.note}  reason={r.reason}  tail={r.tail_names}")

    if not a.expected and not a.no_open:
        print("No --expected given: opening the last photo so you can read the meter.")
        open_photo(last)

    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
