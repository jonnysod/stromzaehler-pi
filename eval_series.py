#!/usr/bin/env python3
"""
Evaluate the whole photo series against the hand readings in referenz.csv:
for every reference time, replay the consolidate run at that moment (last
RING_BUFFER_SIZE photos, compute_value) and check the value.

Two values per reference time:
  sofort      - what the consolidate run at that moment writes
  korrigiert  - what that entry holds after the next run (15 min later) may
                have overwritten it (Abschnitt 7), with the same rules as
                consolidate(): only an existing entry is corrected, and only
                when the later run itself writes an entry
A value is 'richtig' when it equals stand_min or stand_max of the reference.

Reads come from the replay_consolidate cache (multi-crop, selection rule v1).
By default the cache for the CURRENT BOXES/PAD/PSM is used and photos missing
from it are read first (slow the first time). --cache evaluates an existing
cache file instead, e.g. an older configuration as a baseline, without reading.

Examples:
  python3 eval_series.py ~/dev/stromzaehler-testdaten/serie-20261115
  python3 eval_series.py ~/dev/stromzaehler-testdaten/serie-20261115 \\
      --cache ~/dev/stromzaehler-testdaten/serie-20261115/cache/variants_multi_5e37d8a254.json
"""
import argparse
import csv
import json
import logging
import os
from datetime import datetime, timedelta, timezone

from config import RING_BUFFER_SIZE
from consolidate import _compose_wh, _frame_idx_nearest, _resolve_tail_at, compute_value
from replay_consolidate import (_cache_path, _utc, collect_photos, load_reads,
                                select_reads, to_frames)

REF_T_FMT = "%Y-%m-%dT%H:%MZ"   # zeit_utc in referenz.csv
RUN_EVERY = timedelta(minutes=15)


def _fmt(wh):
    return None if wh is None else f"{wh // 100:07d}"


def _verdict(value, ref):
    if value is None:
        return "kein_wert"
    return "richtig" if value in (ref["stand_min"], ref["stand_max"]) else "falsch"


def _corrected(sofort, later_frames, later, t):
    """Value of the entry at t after the run at t + 15 min (see consolidate())."""
    if sofort is None or later.wh is None or not later.mounted:
        return sofort
    idx = _frame_idx_nearest(later_frames, t)
    tail = _resolve_tail_at(later.tail_names, later.mounted, idx)
    if tail is None:
        return sofort
    new = _compose_wh(later.block, later.block_names, tail)
    return sofort if new is None else _fmt(new)


def main():
    p = argparse.ArgumentParser(description="Evaluate the photo series against referenz.csv.")
    p.add_argument("series", help="series directory with the photos and referenz.csv")
    p.add_argument("--cache", default=None,
                   help="evaluate this cache file instead of the one for the current BOXES")
    p.add_argument("--no-anchor-calculation", action="store_true",
                   help="read BOXES unmoved (only without --cache)")
    p.add_argument("--jobs", type=int, default=os.cpu_count(),
                   help="parallel processes for reading missing photos")
    p.add_argument("--details", action="store_true", help="one line per reference time")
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
        cache_file = _cache_path(series, True, 10, 10, anchor)
        cache = load_reads(photos, cache_file, True, 10, 10, anchor, a.jobs)
    frames_all = to_frames(photos, select_reads(cache, names))
    utcs = [_utc(n) for n in names]

    def buffer_up_to(t):
        """Ring buffer of the run at t: photos taken before the end of minute t."""
        end = sum(1 for u in utcs if u < t + timedelta(minutes=1))
        return frames_all[max(0, end - RING_BUFFER_SIZE):end]

    with open(os.path.join(series, "referenz.csv")) as f:
        refs = [r for r in csv.DictReader(f) if r["foto_vorhanden"] == "ja"]

    print(f"cache: {os.path.basename(cache_file)}   {len(refs)} reference times")
    for rel in (False, True):
        counts = {k: {"richtig": 0, "falsch": 0, "kein_wert": 0} for k in ("sofort", "korrigiert")}
        for ref in refs:
            t = datetime.strptime(ref["zeit_utc"], REF_T_FMT).replace(tzinfo=timezone.utc)
            frames = buffer_up_to(t)
            sofort = _fmt(compute_value(frames, relative_confidence=rel).wh)
            later_frames = buffer_up_to(t + RUN_EVERY)
            later = compute_value(later_frames, relative_confidence=rel)
            korr = _corrected(sofort, later_frames, later, t)
            vs, vk = _verdict(sofort, ref), _verdict(korr, ref)
            counts["sofort"][vs] += 1
            counts["korrigiert"][vk] += 1
            if a.details:
                print(f"  rel {'an ' if rel else 'aus'} {ref['zeit_lokal']}  {ref['ablesung']:<24} "
                      f"sofort {sofort or '-':<8} {vs:<10} korrigiert {korr or '-':<8} {vk}")
        for k, c in counts.items():
            print(f"rel. conf {'an ' if rel else 'aus'}  {k:<10}  richtig {c['richtig']:2}  "
                  f"falsch {c['falsch']:2}  kein Wert {c['kein_wert']:2}")


if __name__ == "__main__":
    main()
