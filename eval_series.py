#!/usr/bin/env python3
"""
Evaluate the whole photo series against the hand readings in referenz.csv:
for every reference time, replay the consolidate run at that moment (last
RING_BUFFER_SIZE photos, compute_value) and check the value.

Two values per reference time:
  immediate  - what the consolidate run at that moment writes
  corrected  - what that entry holds after the next run (15 min later) may
               have overwritten it, with the same rules as consolidate():
               only an existing entry is corrected, and only when the later
               run itself writes an entry
A value is 'correct' when it equals stand_min or stand_max of the reference.

Values are Wh; for the comparison they are cut to the 7 meter digits
(100 Wh, rounded down), like the reference.

--chained runs consolidate every 15 minutes over the whole series, like cron,
and keeps the entries those runs write. Each run corrects the entry before
it, exactly as consolidate() does. Without --chained every reference time is
computed on its own, with one later run for the corrected value.

Reads come from the replay_consolidate cache of the chosen --reader
(default READER from config.py): jomjol (raw model outputs, gate applied
when the frames are built) or tesseract (multi-crop, selection rule v1).
By default the cache for the CURRENT configuration is used and photos missing
from it are read first (slow the first time). --cache evaluates an existing
cache file of that reader instead, e.g. an older configuration as a baseline,
without reading.

Examples:
  python3 eval_series.py ~/dev/stromzaehler-testdaten/serie-20261115
  python3 eval_series.py ~/dev/stromzaehler-testdaten/serie-20261115 --reader tesseract
  python3 eval_series.py ~/dev/stromzaehler-testdaten/serie-20261115 --chained
  python3 eval_series.py ~/dev/stromzaehler-testdaten/serie-20261115 --reader tesseract \\
      --cache ~/dev/stromzaehler-testdaten/serie-20261115/cache/variants_multi_5e37d8a254.json
"""
import argparse
import csv
import json
import logging
import os
from datetime import datetime, timedelta, timezone

from boxen import READERS
from config import GATE_MIN_CONF, READER, RING_BUFFER_SIZE
from consolidate import _compose_wh, _frame_idx_nearest, _resolve_tail_at, compute_value
from replay_consolidate import (_cache_path, _utc, collect_photos, load_reads,
                                select_reads, to_frames)

REF_T_FMT = "%Y-%m-%dT%H:%MZ"   # zeit_utc in referenz.csv
RUN_EVERY = timedelta(minutes=15)


def _fmt(wh):
    return None if wh is None else f"{wh // 100:07d}"


def _verdict(value, ref):
    if value is None:
        return "no_value"
    return "correct" if value in (ref["stand_min"], ref["stand_max"]) else "wrong"


def _revised(wh, later_frames, later, t):
    """Wh of the entry at t after a later run has seen more frames, with the
    same rules as consolidate(): only an existing entry is corrected, and only
    when the later run itself writes an entry."""
    if wh is None or later.wh is None or not later.mounted:
        return wh
    idx = _frame_idx_nearest(later_frames, t)
    tail = _resolve_tail_at(later.tail_names, later.mounted, idx)
    if tail is None:
        return wh
    new = _compose_wh(later.block, later.block_names, tail)
    return wh if new is None else new


def _run_chain(buffer_up_to, t_first, t_last, rel, params):
    """consolidate every RUN_EVERY from t_first to t_last, like cron.

    Returns ({t: Wh written by the run at t}, {t: Wh of that entry at the
    end}). Entries only correct the one before them, so the value at the end
    is the value after the next run."""
    entries = []    # oldest first: {"value_raw", "t"}
    written = {}
    t = t_first
    while t <= t_last:
        frames = buffer_up_to(t)
        if frames:
            res = compute_value(frames, relative_confidence=rel, **params)
            if res.wh is not None:
                if entries:
                    prev = entries[-1]
                    prev["value_raw"] = _revised(prev["value_raw"], frames, res, prev["t"])
                entries.append({"value_raw": res.wh, "t": t})
                written[t] = res.wh
        t += RUN_EVERY
    return written, {e["t"]: e["value_raw"] for e in entries}


def main():
    p = argparse.ArgumentParser(description="Evaluate the photo series against referenz.csv.")
    p.add_argument("series", help="series directory with the photos and referenz.csv")
    p.add_argument("--reader", choices=READERS, default=READER,
                   help=f"how the digits are read (default: config.py, {READER})")
    p.add_argument("--cache", default=None,
                   help="evaluate this cache file (of --reader) instead of the one "
                        "for the current configuration")
    p.add_argument("--gate-min-conf", type=int, default=None,
                   help="gate 1 (default: GATE_MIN_CONF[reader] from config.py)")
    p.add_argument("--no-anchor-calculation", action="store_true",
                   help="read BOXES unmoved (only without --cache)")
    p.add_argument("--jobs", type=int, default=os.cpu_count(),
                   help="parallel processes for reading missing photos")
    p.add_argument("--details", action="store_true", help="one line per reference time")
    p.add_argument("--chained", action="store_true",
                   help="run consolidate every 15 min over the whole series, like cron")
    a = p.parse_args()
    logging.getLogger("consolidate").setLevel(logging.WARNING)

    series = os.path.abspath(os.path.expanduser(a.series))
    photos = collect_photos([series])
    names = [os.path.basename(x) for x in photos]
    if a.cache:
        with open(os.path.expanduser(a.cache)) as f:
            cache = json.load(f)
        missing = [n for n in names if n not in cache]
        if missing:
            p.error(f"{len(missing)} photos missing in {a.cache}")
        cache_file = a.cache
    else:
        anchor = not a.no_anchor_calculation
        cache_file = _cache_path(series, a.reader, True, 10, 10, anchor)
        cache = load_reads(photos, cache_file, a.reader, True, 10, 10, anchor, a.jobs)
    frames_all = to_frames(photos, select_reads(cache, names, a.reader, a.gate_min_conf),
                           a.reader)
    params = {k: v for k, v in (("gate_min_conf", a.gate_min_conf),) if v is not None}
    utcs = [_utc(n) for n in names]

    def buffer_up_to(t):
        """Ring buffer of the run at t: photos taken before the end of minute t."""
        end = sum(1 for u in utcs if u < t + timedelta(minutes=1))
        return frames_all[max(0, end - RING_BUFFER_SIZE):end]

    with open(os.path.join(series, "referenz.csv")) as f:
        refs = list(csv.DictReader(f))

    ref_times = [datetime.strptime(r["zeit_utc"], REF_T_FMT).replace(tzinfo=timezone.utc)
                 for r in refs]
    # first quarter mark at or after the first photo
    t_first = utcs[0].replace(second=0, microsecond=0)
    t_first += timedelta(minutes=-t_first.minute % 15)

    gate = GATE_MIN_CONF[a.reader] if a.gate_min_conf is None else a.gate_min_conf
    mode = "chained" if a.chained else "each time on its own"
    print(f"reader: {a.reader}   cache: {os.path.basename(cache_file)}   "
          f"gate {gate}   {mode}   {len(refs)} reference times")
    for rel in (False, True):
        counts = {k: {"correct": 0, "wrong": 0, "no_value": 0} for k in ("immediate", "corrected")}
        if a.chained:
            written, final = _run_chain(buffer_up_to, t_first, max(ref_times) + RUN_EVERY,
                                        rel, params)
        for ref, t in zip(refs, ref_times):
            if a.chained:
                immediate, corrected = _fmt(written.get(t)), _fmt(final.get(t))
            else:
                immediate_wh = compute_value(buffer_up_to(t), relative_confidence=rel, **params).wh
                later_frames = buffer_up_to(t + RUN_EVERY)
                later = compute_value(later_frames, relative_confidence=rel, **params)
                immediate = _fmt(immediate_wh)
                corrected = _fmt(_revised(immediate_wh, later_frames, later, t))
            vi, vc = _verdict(immediate, ref), _verdict(corrected, ref)
            counts["immediate"][vi] += 1
            counts["corrected"][vc] += 1
            if a.details:
                print(f"  rel {'on ' if rel else 'off'} {ref['zeit_lokal']}  {ref['ablesung']:<24} "
                      f"immediate {immediate or '-':<8} {vi:<9} corrected {corrected or '-':<8} {vc}")
        for k, c in counts.items():
            print(f"rel. conf {'on ' if rel else 'off'}  {k:<10}  correct {c['correct']:2}  "
                  f"wrong {c['wrong']:2}  no value {c['no_value']:2}")


if __name__ == "__main__":
    main()
