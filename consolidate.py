#!/usr/bin/env python3
"""
Quarter-hour consolidation: turn the ring buffer into one authoritative
Wh integer + photo + entry.json, then commit and push.

How the value is found:

  - Carry-first: the carry decides where block and tail meet, not a majority
    vote made up front. The tail always starts with two digits [d6, Z]: a Z
    overflow can only be judged together with d6. Treating both as one
    number enforces that automatically.
  - Staircase with kipp rule: legal successors are mounted right away;
    contradictions need three monotone confirmations to kipp (roll back) the
    tail anchor, if necessary back past the seed. A confirmation of the
    history only resets running contradictions when it was read at least as
    surely as the surest of them. This protects against the +1 ratchet error
    and against a wrong seed.
  - Step limit per frame from MAX_POWER_W, not from the 15-minute limit.
  - Empty Z at the boundary frame: one-level reconstruction from the d6 of
    the boundary frame against the last tail anchor.
  - Git carries the integrity: no entry_hash/prev_hash. Only image_hash stays,
    as the fixed link between entry and photo.
  - The newest entry can be overwritten: the ring buffer spans two windows,
    so a spike at the boundary can be corrected in the next run by the
    frames that have arrived since.

Everything is computed in Wh and independent of the reader: every box gives
{"value": float | None, "conf": int}. The tail is one Wh number including Z
(Z × 100, rounded to 10 Wh), period 1000 × 10^(d digits in the tail). Whole
d digits: subtract the overhang of Z over 9 while a carry is running, then
round (_frame_digits). For Tesseract (whole numbers) this is plain rounding.

Terms:
  block        digits left of the tail, voted over all frames
  tail         digits right of the block that move in the window, as one Wh number
  staircase    the sequence of tail values that were accepted (mounted)
  mounted      accepted into the staircase
  tail anchor  the last mounted tail value; the next frame is compared to it
  seed         the first mounted tail value of a run
  gate 1       a frame counts only if every tail digit is recognized with
               conf >= gate_min_conf
  gate 2       case A: legal successor of the tail anchor -> mounted;
               case B: contradiction -> collected as candidate
  kipp         (German "kippen", to tip over) roll the staircase back once
               enough candidates agree among themselves
  boundary     the quarter-hour mark; the boundary frame is frames[-1]

Run via cron:
  0,15,30,45 * * * *  /home/jonny/venv-litert/bin/python /home/jonny/stromzaehler-pi/consolidate.py
"""
import hashlib
import json
import logging
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

# tick (camera/GPIO) is imported only in consolidate() and __main__, so the
# pure core compute_value() can be imported without Pi hardware (replay on
# the Mac).
from config import (
    DATA_REPO_DIR,
    RING_BUFFER_PATH,
    CONSOLIDATE_LOOKBACK,
    GATE_MIN_CONF,
    KIPP_AFTER,
    KIPP_RELATIVE_CONFIDENCE,
    MAX_POWER_W,
    KEEP_PHOTO_PATH,
    INITIAL_VALUE,
    INITIAL_VALUE_TIMESTAMP,
    READER,
    SEARCH_DAYS_FOR_PLAUSIBLE_DATA,
)

# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------
_TS_FMT = "%Y-%m-%dT%H:%M:%S"
# The format ends in Z, so asctime must be UTC (logging uses local time by default).
logging.Formatter.converter = time.gmtime
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)sZ %(levelname)s %(message)s",
    datefmt=_TS_FMT,
)
log = logging.getLogger(__name__)

DATA_DIR = os.path.join(DATA_REPO_DIR, "data")

# Timestamp formats (consistent with tick.py)
_FOLDER_FMT   = "%Y%m%dT%H%M%S"        # folder name
_ENTRY_FMT    = "%Y-%m-%dT%H:%M:%S"    # entry.json "timestamp"
_FRAME_T_FMT  = "%Y-%m-%dT%H:%M:%S"    # frame "t" (as tick.py writes it)

# Digit order as in the frames (left -> right)
BOX_NAMES = ["d1", "d2", "d3", "d4", "d5", "d6", "Z"]

# Order in which the tail is widened to the left when the carry runs past
# the two-digit [d6, Z] trajectory (cascade).
TAIL_WIDEN_ORDER = ["d5", "d4", "d3", "d2", "d1"]

# Place value of the d digits in Wh (d6 = whole kWh). Z has no fixed place
# value; it enters as a Wh number (_z_wh).
PLACE_WH = {"d1": 10 ** 8, "d2": 10 ** 7, "d3": 10 ** 6,
            "d4": 10 ** 5, "d5": 10 ** 4, "d6": 10 ** 3}


# ---------------------------------------------------------------------------
# Reads -> digits / Wh
# ---------------------------------------------------------------------------

def _read(frame: dict, name: str) -> tuple:
    """(value, conf) of one box in the frame; (None, 0) if it is missing."""
    r = frame["reads"].get(name) or {}
    return r.get("value"), r.get("conf", 0)


def _round_half_up(x: float) -> int:
    """Round half up (Python's round() rounds 6.5 to 6)."""
    return math.floor(x + 0.5)


def _z_wh(value: float) -> int:
    """Z value -> Wh, rounded to 10 Wh, range 0 ... 1000.
    No mod: Z = 9.97 gives 1000 Wh. Together with d6 from _frame_digits
    (d6 = 6.97 -> round(6.97 - 0.97) = 6) this gives the right tail value
    6000 + 1000 = 7000."""
    return _round_half_up(value * 10) * 10


def _tail_period(tail_names: list) -> int:
    """Period of the tail in Wh: 1000 × 10^(number of d digits), so
    10 000 Wh for [d6, Z]."""
    return 10 ** (len(tail_names) + 2)


def _frame_digits(frame: dict) -> dict:
    """
    Whole digits d1..d6 of a frame.

    Mechanics of the roll counter: a roll turns only while the roll to its
    right turns from its 9 to 0, and then in step with it. A carry therefore
    always starts at Z: d6 turns while Z goes from 9 to 0; d5 only if d6 also
    stands on 9, and so on. All rolls that are turning along stand above
    their whole digit by the same amount: the overhang of Z over 9.

    Rule:
      overhang = Z - 9 if Z > 9, else 0
      for d6, d5, ..., d1:
          digit = round(value - overhang) mod 10
          if the digit is not 9, the carry ends here: overhang = 0
          for all digits further left (they stand still)

    Subtracting the overhang and then rounding tolerates a read error of
    ±0.5 per roll.

    Examples:
      Z = 9.05, d6 = 9.98 (actually stands at 0.05), d5 = 8.0039:
        d6 = round(9.98 - 0.05) = 10 -> 0. Not 9, so the carry ends:
        d5 = round(8.0039) = 8. Rounding down instead of subtracting the
        overhang would give d6 = 9.
      Cascade 0536699 -> 0536700, Z = 9.77, d6 = 9.86, d5 = 6.64:
        d6 = round(9.86 - 0.77) = 9, the carry continues;
        d5 = round(6.64 - 0.77) = 6, it ends; d4 and further left are rounded.

    The 9 is the digit from which a roll takes the next one along, not a
    threshold. Measured on serie-20261115 (median of d6 above its whole
    digit, by Z): d6 stands still up to Z ≈ 9.1, catches up by Z ≈ 9.4 and
    then turns in step with Z. The deviation (≤ 0.1) is well within the
    ±0.5 that rounding tolerates.

    Digit not recognized (value None): digit None, and further left is
    rounded without overhang (assumed: the carry ends here). For the tail
    this has no effect, gate 1 drops such frames anyway.
    Tesseract gives whole numbers and Z <= 9: the overhang is always 0 and
    the rule is plain rounding.

    Returns: {name: (digit | None, conf)} for d1..d6.
    """
    digits = {}
    z, _ = _read(frame, "Z")
    overhang = z - 9 if z is not None and z > 9 else 0.0
    for name in reversed(BOX_NAMES[:-1]):           # d6, d5, ..., d1
        value, conf = _read(frame, name)
        if value is None:
            digits[name] = (None, conf)
            overhang = 0.0
            continue
        digit = _round_half_up(value - overhang) % 10
        digits[name] = (digit, conf)
        if digit != 9:
            overhang = 0.0                          # the carry ends here
    return digits


def _frame_digit(frame: dict, name: str) -> tuple:
    """(whole digit, conf) of one d digit in this frame; (None, conf) if the
    box is not recognized. See _frame_digits."""
    return _frame_digits(frame)[name]


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------

def _fmt_folder(dt: datetime) -> str:
    return dt.strftime(_FOLDER_FMT) + "Z"


def _fmt_entry(dt: datetime) -> str:
    return dt.strftime(_ENTRY_FMT) + "Z"


def _parse_entry(s: str) -> datetime:
    return datetime.strptime(s, _ENTRY_FMT + "%z")


def _parse_frame_t(s: str) -> datetime:
    return datetime.strptime(s, _FRAME_T_FMT + "%z")


def _floor_to_quarter(dt: datetime) -> datetime:
    return dt.replace(minute=(dt.minute // 15) * 15, second=0, microsecond=0)


# ---------------------------------------------------------------------------
# Read the buffer
# ---------------------------------------------------------------------------

def _load_frames() -> list:
    """Loads the whole ring buffer (up to RING_BUFFER_SIZE frames). It spans
    about two windows, which the overwriting of the previous entry needs."""
    if not os.path.isfile(RING_BUFFER_PATH):
        return []
    with open(RING_BUFFER_PATH, encoding="utf-8") as f:
        return json.load(f).get("frames", [])


# ---------------------------------------------------------------------------
# Confidence-weighted majority (for block digits)
# ---------------------------------------------------------------------------

def _weighted_vote(readings: list) -> tuple:
    """
    readings: list of (digit, confidence). None digits are ignored.
    Returns (winning digit, total weight), (None, 0) if nothing valid is there.
    """
    weights = {}
    for digit, conf in readings:
        if digit is not None:
            weights[digit] = weights.get(digit, 0) + max(conf, 1)
    if not weights:
        return None, 0
    winner = max(weights, key=lambda d: weights[d])
    return winner, weights[winner]


def _vote_block(frames: list, block_names: list) -> dict:
    """For each block digit the confidence-weighted majority over all frames,
    over the whole digits from _frame_digits."""
    result = {}
    for name in block_names:
        readings = [_frame_digit(frame, name) for frame in frames]
        winner, _ = _weighted_vote(readings)
        result[name] = winner
    return result


# ---------------------------------------------------------------------------
# Step limit: a bound on magnitude from MAX_POWER_W, not on order
# ---------------------------------------------------------------------------

def _step_limit_wh(elapsed_min: float, max_power_w: int) -> int:
    """
    Largest allowed step in Wh: ceil(MAX_POWER_W * elapsed_min / 60), with a
    1-minute floor (10000 W -> 167 Wh per minute).
    The floor guards against Δt <= 0 after NTP jumps back in time. The order
    of the frames is not affected, only how far one step may jump.
    """
    elapsed_min = max(elapsed_min, 1)
    return max(1, math.ceil(max_power_w * elapsed_min / 60))


# Steps back of less than half a Z digit (100 Wh) are read noise of the
# continuous Z value (measured on serie-20261115: up to 40 Wh, in about 8 % of
# the steps). Real misreads are at least one Z digit and stay contradictions
# for the kipp rule. Tesseract gives whole Z digits only, so for Tesseract the
# tolerance never applies.
NOISE_BACK_WH = 50


def _legal_step(prev_val: int, val: int, elapsed_min: float, period: int,
                max_power_w: int):
    """
    Is val a legal successor of prev_val (both tail Wh mod period)?
    The only place that decides this: the staircase, the candidates'
    staircase and the rollback base of the kipp rule all use the same rule.

    Returns (step_wh, tail_anchor) or None (contradiction):
      back by less than NOISE_BACK_WH -> (0, prev_val): noise, confirms the
          tail anchor, which keeps its value (otherwise the staircase would
          follow the noise downwards)
      forward up to the step limit, mod wrap included -> (diff, val)
    The step back is checked first: after a very long pause (limit almost a
    whole period) a small step back is more plausible than a step forward by
    almost the whole period.
    """
    diff = (val - prev_val) % period
    if 0 < period - diff < NOISE_BACK_WH:
        return 0, prev_val
    if diff <= _step_limit_wh(elapsed_min, max_power_w):
        return diff, val
    return None


# ---------------------------------------------------------------------------
# Tail value per frame
# ---------------------------------------------------------------------------

def _frame_tail_value(frame: dict, tail_names: list):
    """
    Tail of a frame as a Wh number mod period, e.g. [d6, Z]:
    d6 × 1000 + Z_Wh; in a cascade d5 × 10 000 is added, and so on.
    Returns (wh, min confidence), or (None, None) if any tail digit is not
    recognized in this frame (gate 1, the "value" part).
    """
    wh, confs = 0, []
    for name in tail_names:
        if name == "Z":
            value, conf = _read(frame, "Z")
            if value is None:
                return None, None
            wh += _z_wh(value)
        else:
            digit, conf = _frame_digit(frame, name)
            if digit is None:
                return None, None
            wh += digit * PLACE_WH[name]
        confs.append(conf)
    return wh % _tail_period(tail_names), min(confs)


# ---------------------------------------------------------------------------
# Kipp rule: a staircase over the tail trajectory that can be rolled back
# ---------------------------------------------------------------------------

def _candidates_form_staircase(candidates: list, period: int, max_power_w: int) -> bool:
    """Checks whether the collected contradicting candidates form a
    consistent, monotone mini staircase among themselves (otherwise it is
    noise and nothing is kipped)."""
    prev_val, prev_t = None, None
    for _idx, val, _conf, t in candidates:
        if prev_val is not None:
            elapsed_min = (t - prev_t).total_seconds() / 60
            step = _legal_step(prev_val, val, elapsed_min, period, max_power_w)
            if step is None:
                return False
            val = step[1]
        prev_val, prev_t = val, t
    return True


def _find_rollback_base(history: list, first_candidate: tuple, period: int,
                         max_power_w: int):
    """
    Searches the mount history backwards for the most recent point from which
    the first candidate would be a legal step. The tail anchor is reset to
    that point: everything after it (the spike) was the mistake and is
    dropped, instead of wrongly being carried on from the spike as a huge
    forward wrap.

    None = no point fits, the seed itself was wrong (the caller then drops
    the whole history).
    """
    _cidx, cval, _cconf, ct = first_candidate
    for pos in range(len(history) - 1, -1, -1):
        _idx, val, _abs, t, _conf = history[pos]
        elapsed_min = (ct - t).total_seconds() / 60
        if elapsed_min <= 0:
            continue
        if _legal_step(val, cval, elapsed_min, period, max_power_w) is not None:
            return pos
    return None


def _try_kipp(history: list, candidates: list, kipp_after: int,
              period: int, max_power_w: int, relative_confidence: bool = False):
    """
    Checks whether the collected contradictions may kipp the history.

    Rule: the last kipp_after candidates must form a staircase among
    themselves. Rollback base = the most recent point of the history they
    connect to legally; if there is none, the seed itself was wrong and the
    whole history is dropped.

    With relative_confidence (experimental) only "strong" candidates count:
    conf >= the highest confidence in the history that the kipp would drop
    ("counter-evidence must be at least as sure as what it drops"). Weaker
    candidates in between are skipped but don't break the sequence. The bar
    depends on the rollback base, and that on the first chosen candidate -
    hence iterative: find the bar, drop weaker candidates, check again. The
    selection only shrinks, so the loop ends. Without relative_confidence
    the bar is 0.

    Returns: (new_history, wrong_seed) after a kipp, or None (no kipp).
    wrong_seed = True if the whole history was dropped.
    """
    strong = list(candidates)
    while len(strong) >= kipp_after:
        recent = strong[-kipp_after:]
        if not _candidates_form_staircase(recent, period, max_power_w):
            return None

        base_pos = _find_rollback_base(history, recent[0], period, max_power_w)
        kept = history[:base_pos + 1] if base_pos is not None else []
        discarded = history[len(kept):]
        required_conf = max((h[4] for h in discarded), default=0) if relative_confidence else 0

        if all(conf >= required_conf for _i, _v, conf, _t in recent):
            # Kipp. If no point of the history fits (base_pos None), the
            # whole history is dropped and the first candidate becomes the
            # new seed.
            new_history = list(kept)
            for cidx, cval, cconf, ct in recent:
                if not new_history:
                    new_history.append((cidx, cval, cval, ct, cconf))
                    continue
                _li, lv, la, lt, _lc = new_history[-1]
                # legal by construction: base -> first candidate checked by
                # _find_rollback_base, candidates among themselves by
                # _candidates_form_staircase
                step, tail_anchor = _legal_step(lv, cval, (ct - lt).total_seconds() / 60,
                                                period, max_power_w)
                new_history.append((cidx, tail_anchor, la + step, ct, cconf))
            return new_history, base_pos is None

        narrowed = [c for c in strong if c[2] >= required_conf]
        if len(narrowed) == len(strong):
            return None
        strong = narrowed
    return None


def _unroll_tail_staircase(frames: list, tail_names: list,
                            gate_min_conf: int, kipp_after: int,
                            max_power_w: int, relative_confidence: bool = False,
                            trace: list = None) -> list:
    """
    Builds the staircase over the tail trajectory in Wh (mod _tail_period).

    Frames are walked in append order (index 0 -> end = the physical order of
    capture, not sorted by 't').

    Per frame, two gates:
      Gate 1 "recognized": every tail digit has a value, and the smallest
        conf >= gate_min_conf. Otherwise the frame is skipped (counts nowhere).
      Gate 2 "mounted":
        Case A (legal successor by _legal_step: step <= limit, mod wrap
          included, or a step back < NOISE_BACK_WH as noise) -> mounted
          right away. The candidate list is only cleared if this confirmation
          was read at least as surely as the surest collected contradiction;
          otherwise a single weak misread that happens to fit a wrong history
          would reset a correction in progress.
        Case B (contradiction) -> collected as candidate. A kipp happens when
          the last kipp_after candidates form a monotone mini staircase (see
          _try_kipp; optionally only "strong" candidates, see
          KIPP_RELATIVE_CONFIDENCE). The mount history is then RESET to the
          last fitting point (the spike drops out completely instead of being
          counted as a forward wrap), and the candidates are mounted again
          from there. If no point fits, the seed itself was wrong and the
          whole history is dropped.

    The tail anchor for the next comparison is always the last MOUNTED value
    (= end of the mount history), never the last merely recognized one.
    The seed (first solid read) is set unchecked; since a kipp can drop the
    whole history, the seed can be kipped too.

    Returns: mounted = [(frame_idx, absolute_value), ...], ascending by idx.
    absolute_value is NOT limited to 'period': values >= period show that the
    carry runs past this tail width (see _determine_tail).

    trace (optional, diagnostics only): one entry per frame,
      {"idx", "step"} with step "skip" (gate 1 failed), "seed", "A", "B";
      on a kipp additionally {"idx", "step": "kipp", "discarded": [idx, ...],
      "mounted": [idx, ...], "wrong_seed": bool} - frames dropped and frames
      newly mounted by the kipp. Does not change the result.
    """
    def note(**entry):
        if trace is not None:
            trace.append(entry)

    period = _tail_period(tail_names)
    history = []  # [(frame_idx, value_mod_period, absolute_value, t, conf), ...]
    candidates = []  # [(frame_idx, value_mod_period, conf, t), ...]

    for idx, frame in enumerate(frames):
        value, conf = _frame_tail_value(frame, tail_names)
        if value is None or conf < gate_min_conf:
            note(idx=idx, step="skip")
            continue  # gate 1 failed

        t = _parse_frame_t(frame["t"])

        if not history:
            # First solid read = seed, set without a check.
            history.append((idx, value, value, t, conf))
            candidates = []
            note(idx=idx, step="seed")
            continue

        _a_idx, a_val, a_abs, a_t, _a_conf = history[-1]
        elapsed_min = (t - a_t).total_seconds() / 60
        step = _legal_step(a_val, value, elapsed_min, period, max_power_w)

        if step is not None:
            # Case A: legal successor (also across a wrap, e.g. Z 980 -> 20 Wh
            # with d6 + 1 gives diff = 40, because d6 is part of the joint
            # number - this enforces "joint with d6" automatically; without a
            # d6 tick the diff would be huge and end up below). A small step
            # back (noise) confirms the tail anchor: step 0, anchor unchanged.
            diff, tail_anchor = step
            history.append((idx, tail_anchor, a_abs + diff, t, conf))
            note(idx=idx, step="A")
            if candidates and conf >= max(c[2] for c in candidates):
                candidates = []
        else:
            # Case B: contradiction -> collect as candidate, history stays for now.
            candidates.append((idx, value, conf, t))
            note(idx=idx, step="B")
            kipped = _try_kipp(history, candidates, kipp_after, period,
                               max_power_w, relative_confidence)
            if kipped is not None:
                new_history, wrong_seed = kipped
                old_idx = {h[0] for h in history}
                kept = {h[0] for h in new_history}
                note(idx=idx, step="kipp", wrong_seed=wrong_seed,
                     discarded=[h[0] for h in history if h[0] not in kept],
                     mounted=[h[0] for h in new_history if h[0] not in old_idx])
                history = new_history
                candidates = []

    return [(idx, abs_val) for idx, _val, abs_val, _t, _conf in history]


def _determine_tail(frames: list, gate_min_conf: int, kipp_after: int,
                     max_power_w: int, relative_confidence: bool = False):
    """
    Finds the smallest tail width that carries the observed carry completely.
    Always starts with two digits [d6, Z] - Z can never be validated alone,
    an overflow needs d6 read along with it. Widens to the left step by step
    (d5, d4, ...) as long as the carry runs past the current width.

    Returns: (tail_names, mounted, period, trace) for the final width.
    trace see _unroll_tail_staircase (diagnostics only).
    """
    tail_names = ["d6", "Z"]
    widen_pool = list(TAIL_WIDEN_ORDER)

    while True:
        period = _tail_period(tail_names)
        trace = []
        mounted = _unroll_tail_staircase(
            frames, tail_names, gate_min_conf, kipp_after, max_power_w,
            relative_confidence, trace,
        )
        if not mounted:
            return tail_names, mounted, period, trace  # no solid read at all

        carry = mounted[-1][1] // period
        if carry == 0 or not widen_pool:
            return tail_names, mounted, period, trace

        log.info(
            "Carry runs past tail %s (carry=%d) - widening to the left.",
            tail_names, carry,
        )
        tail_names = [widen_pool.pop(0)] + tail_names


# ---------------------------------------------------------------------------
# Empty Z at the boundary frame: one-level reconstruction
# ---------------------------------------------------------------------------

def _local_digit_vote(frames: list, name: str, end_idx: int, lookback: int,
                       gate_min_conf: int) -> tuple:
    """Confidence-weighted majority of the whole digit of 'name' over the last
    `lookback` frames up to end_idx (inclusive). For d6 at the boundary,
    lookback=1 is used (only the boundary frame itself counts, gated by
    confidence) - a larger window would be diluted by older frames if d6
    ticks right at the boundary frame (the old value wrongly wins the
    majority), or would wrongly fill in if the boundary frame itself is empty."""
    start = max(0, end_idx - lookback + 1)
    readings = []
    for frame in frames[start:end_idx + 1]:
        digit, conf = _frame_digit(frame, name)
        if conf >= gate_min_conf:
            readings.append((digit, conf))
    return _weighted_vote(readings)


def _reconstruct_boundary(frames: list, tail_names: list, mounted: list,
                          gate_min_conf: int):
    """
    One-level reconstruction: the boundary frame has no solid Z, but maybe a
    solid d6. Tail anchor = last frame where d6 AND Z were read solidly in the
    same photo (= last mounted point, since mounting requires exactly that).

    d6_boundary == d6_anchor     -> Z_Wh = Z_Wh of the anchor   (lower bound)
    d6_boundary == d6_anchor + 1 -> Z_Wh = 0                    (overflow just happened)
    otherwise                    -> not reconstructable

    d6_boundary is the whole digit from _frame_digits; since Z is missing at
    the boundary frame, it is rounded without overhang.

    Only implemented for the standard case where the tail is exactly
    [..., d6, Z] (always true as long as no cascade carry ran further left).
    In a cascade this deliberately does NOT guess deeper - an honest gap is
    better than a second, stacked assumption. The depth of reconstruction is
    limited to one level, unlike the arithmetic carry propagation in
    _determine_tail.

    Returns: (tail_wh, note) or (None, None).
    """
    if not mounted or len(tail_names) < 2 or tail_names[-2:] != ["d6", "Z"]:
        return None, None

    boundary_idx = len(frames) - 1
    _last_idx, last_abs = mounted[-1]
    tail_l = last_abs % _tail_period(tail_names)

    d6_l = (tail_l // PLACE_WH["d6"]) % 10
    z_l = tail_l % PLACE_WH["d6"]

    d6_boundary, _conf = _local_digit_vote(
        frames, "d6", boundary_idx, lookback=1, gate_min_conf=gate_min_conf,
    )
    if d6_boundary is None:
        return None, None

    if d6_boundary == d6_l:
        z_reconstructed = z_l
    elif d6_boundary == (d6_l + 1) % 10:
        z_reconstructed = 0
    else:
        return None, None  # neither stable nor exactly +1 -> not reconstructable

    # Digits above d6 (if the tail is wider than 2) are taken unchanged from
    # the tail anchor - with carry 0 they were demonstrably stable there.
    upper_part = tail_l - tail_l % PLACE_WH["d5"]
    tail_wh = upper_part + d6_boundary * PLACE_WH["d6"] + z_reconstructed
    return tail_wh, "z_reconstructed_from_d6"


def _resolve_boundary_tail(frames: list, tail_names: list, mounted: list,
                           gate_min_conf: int):
    """
    Tail value in Wh for the boundary frame (= frames[-1]).
    Preferred: the boundary frame itself was mounted in the staircase -> use it.
    Fallback: one-level reconstruction from d6.
    Otherwise: (None, None) -> no entry.
    """
    if not mounted:
        return None, None

    boundary_idx = len(frames) - 1
    last_idx, last_abs = mounted[-1]

    if last_idx == boundary_idx:
        return last_abs % _tail_period(tail_names), None

    return _reconstruct_boundary(frames, tail_names, mounted, gate_min_conf)


# ---------------------------------------------------------------------------
# Compose the value
# ---------------------------------------------------------------------------

def _compose_wh(block: dict, block_names: list, tail_wh):
    """Block digits × place value (d1 = 10⁸ … d5 = 10⁴ Wh) + tail in Wh.
    None if a block digit has no winner or the tail is missing."""
    if tail_wh is None:
        return None
    wh = tail_wh
    for name in block_names:
        digit = block.get(name)
        if digit is None:
            return None
        wh += digit * PLACE_WH[name]
    return wh


# ---------------------------------------------------------------------------
# Plausibility
# ---------------------------------------------------------------------------

def _get_previous_entry():
    """Find the newest existing entry.json.
    Returns: (folder name, entry dict) or (None, None).
    Must be called before os.makedirs() for the new entry folder, otherwise it
    finds its own, just created empty folder."""
    if not os.path.isdir(DATA_DIR):
        return None, None
    for name in sorted(os.listdir(DATA_DIR), reverse=True):
        path = os.path.join(DATA_DIR, name, "entry.json")
        if os.path.isfile(path):
            with open(path) as f:
                return name, json.load(f)
    return None, None


def _get_last_plausible_entry():
    """Forward pass over all entries; returns the last plausible one
    (ignores the stored 'plausible' field, looks only at value_raw/timestamp)."""
    if INITIAL_VALUE:
        last = {"value_raw": INITIAL_VALUE, "timestamp": INITIAL_VALUE_TIMESTAMP}
    else:
        last = None

    if not os.path.isdir(DATA_DIR):
        return last

    cutoff = datetime.now(timezone.utc) - timedelta(days=SEARCH_DAYS_FOR_PLAUSIBLE_DATA)
    for name in sorted(os.listdir(DATA_DIR)):
        try:
            dt = datetime.strptime(name, _FOLDER_FMT + "%z")
        except ValueError:
            continue
        if dt < cutoff:
            continue
        path = os.path.join(DATA_DIR, name, "entry.json")
        if not os.path.isfile(path):
            continue
        with open(path) as f:
            data = json.load(f)
        if _check_plausibility(data.get("value_raw"), data.get("timestamp"), last):
            last = data
    return last


def _check_plausibility(value_raw, current_ts, previous_entry) -> bool:
    """Checks whether value_raw (Wh integer) is plausible against the previous
    entry: not backwards, and at most MAX_POWER_W × elapsed_min / 60 Wh more
    (the same formula as the step limit per frame)."""
    if not isinstance(value_raw, int):
        return False
    if previous_entry is None:
        return True

    prev_raw = previous_entry.get("value_raw")
    if not isinstance(prev_raw, int):
        return True  # previous entry itself not reliable, no comparison possible

    try:
        prev_time = _parse_entry(previous_entry["timestamp"])
        curr_time = _parse_entry(current_ts)
    except (TypeError, ValueError, KeyError):
        return True

    elapsed_minutes = max((curr_time - prev_time).total_seconds() / 60, 1)
    max_allowed = MAX_POWER_W * elapsed_minutes / 60
    diff = value_raw - prev_raw
    return 0 <= diff <= max_allowed


# ---------------------------------------------------------------------------
# Write (Git carries the integrity: no entry_hash/prev_hash)
# ---------------------------------------------------------------------------

def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def _write_entry(entry_dir: str, timestamp_str: str, value_wh: int,
                  plausible: bool, note: str = None) -> str:
    """Writes entry.json and moves the boundary photo. Git carries the
    integrity, so no entry_hash/prev_hash - only image_hash as the fixed link
    to the photo."""
    foto_dst = os.path.join(entry_dir, "foto.jpg")
    os.replace(KEEP_PHOTO_PATH, foto_dst)
    image_hash = _sha256_file(foto_dst)

    entry = {
        "timestamp": timestamp_str,
        "value_raw": value_wh,
        "plausible": plausible,
        "image_hash": image_hash,
    }
    if note:
        entry["note"] = note

    entry_file = os.path.join(entry_dir, "entry.json")
    with open(entry_file, "w") as f:
        json.dump(entry, f, indent=2)
    return entry_file


# ---------------------------------------------------------------------------
# Overwrite the previous entry if needed
# ---------------------------------------------------------------------------

def _frame_idx_nearest(frames: list, target_dt: datetime):
    """Index of the frame whose 't' is closest to target_dt."""
    best_idx, best_diff = None, None
    for idx, frame in enumerate(frames):
        t = _parse_frame_t(frame["t"])
        diff = abs((t - target_dt).total_seconds())
        if best_diff is None or diff < best_diff:
            best_idx, best_diff = idx, diff
    return best_idx


def _resolve_tail_at(tail_names: list, mounted: list, target_idx: int):
    """Tail value in Wh at the last mounted point with idx <= target_idx.
    'mounted' is final after the complete walk - points kipped in
    retroactively are already in it correctly."""
    period = _tail_period(tail_names)
    candidate = None
    for idx, abs_val in mounted:
        if idx <= target_idx:
            candidate = abs_val
        else:
            break
    if candidate is None:
        return None
    return candidate % period


def _maybe_overwrite_previous(frames: list, tail_names: list, mounted: list,
                               block: dict, block_names: list,
                               previous_folder: str, previous_entry: dict):
    """
    Recomputes the immediately previous entry with the frames now available
    after it (the ring buffer spans two windows). Only value_raw and note are
    overwritten; foto.jpg/image_hash stay untouched - the photo is and stays
    the fixed reference, the value is an annotation that can be revised.
    Without a hash chain no entry chain breaks; the Git history itself is
    the audit log.

    Returns True if it actually overwrote (for the commit).
    """
    if previous_folder is None or previous_entry is None:
        return False

    try:
        prev_dt = _parse_entry(previous_entry["timestamp"])
    except (KeyError, ValueError):
        return False

    target_idx = _frame_idx_nearest(frames, prev_dt)
    if target_idx is None:
        return False

    tail_wh = _resolve_tail_at(tail_names, mounted, target_idx)
    if tail_wh is None:
        return False

    new_wh = _compose_wh(block, block_names, tail_wh)
    if new_wh is None:
        return False

    old_wh = previous_entry.get("value_raw")
    if new_wh == old_wh:
        return False  # nothing to correct

    log.info(
        "Correcting previous entry %s: %s Wh -> %s Wh",
        previous_entry["timestamp"], old_wh, new_wh,
    )

    entry_file = os.path.join(DATA_DIR, previous_folder, "entry.json")
    if not os.path.isfile(entry_file):
        return False

    updated = dict(previous_entry)
    updated["value_raw"] = new_wh
    updated["note"] = "value_revised"
    # plausible is deliberately not re-evaluated here (it would need the
    # entry before the previous one) - _get_last_plausible_entry() works it
    # out correctly in its next forward pass anyway.

    with open(entry_file, "w") as f:
        json.dump(updated, f, indent=2)

    return True


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------

def _git_commit_push(timestamp_str: str, entry_dir: str,
                      previous_folder: str = None, previous_overwritten: bool = False):
    subprocess.run(["git", "add", entry_dir], cwd=DATA_REPO_DIR, check=True)
    if previous_overwritten and previous_folder:
        prev_dir = os.path.join(DATA_DIR, previous_folder)
        subprocess.run(["git", "add", prev_dir], cwd=DATA_REPO_DIR, check=True)

    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=DATA_REPO_DIR)
    if diff.returncode == 0:
        log.info("Nothing to commit.")
        return

    msg = f"feat: measurement {timestamp_str}"
    if previous_overwritten:
        msg += " (+ correction of previous entry)"
    subprocess.run(["git", "commit", "-m", msg], cwd=DATA_REPO_DIR, check=True)
    subprocess.run(["git", "push"], cwd=DATA_REPO_DIR, check=True)


# ---------------------------------------------------------------------------
# Pure core: frames -> value (no input/output)
# ---------------------------------------------------------------------------

@dataclass
class ValueResult:
    """Result of compute_value().

    wh     : Wh integer at the boundary frame, None = no entry
    note   : e.g. "z_reconstructed_from_d6", otherwise None
    reason : why there is no value (only set when wh is None)
    The other fields are intermediate results that overwriting the previous
    entry reuses.
    """
    wh: Optional[int] = None
    note: Optional[str] = None
    reason: Optional[str] = None
    tail_names: list = field(default_factory=list)
    mounted: list = field(default_factory=list)
    block: dict = field(default_factory=dict)
    block_names: list = field(default_factory=list)
    trace: list = field(default_factory=list)  # staircase log, diagnostics only


def _frames_reader(frames: list) -> str:
    """Reader that read the frames (field "reader" in the frame, otherwise
    READER from config.py)."""
    return (frames[-1].get("reader") if frames else None) or READER


def compute_value(frames: list,
                  gate_min_conf: Optional[int] = None,
                  kipp_after: int = KIPP_AFTER,
                  max_power_w: int = MAX_POWER_W,
                  lookback: int = CONSOLIDATE_LOOKBACK,
                  relative_confidence: bool = KIPP_RELATIVE_CONFIDENCE) -> ValueResult:
    """
    Compute the value in Wh at the boundary frame (= frames[-1]) from the buffer.

    Pure function: reads no files, calls no camera, writes nothing. The live
    path (consolidate) and the replay test bench call the same function. The
    parameters default to the config values so the test bench can vary them.
    gate_min_conf (gate 1) None = GATE_MIN_CONF of the reader that read the
    frames.
    """
    if gate_min_conf is None:
        gate_min_conf = GATE_MIN_CONF[_frames_reader(frames)]

    # ── Carry-first: tail width + staircase ───────────────────────────────
    tail_names, mounted, _period, trace = _determine_tail(
        frames, gate_min_conf, kipp_after, max_power_w, relative_confidence,
    )
    block_names = [n for n in BOX_NAMES if n not in tail_names]
    log.info("Tail: %s  Block: %s", tail_names, block_names)

    result = ValueResult(tail_names=tail_names, mounted=mounted,
                         block_names=block_names, trace=trace)

    if not mounted:
        result.reason = "No solid tail read in the buffer"
        return result

    cutoff_idx = max(0, len(frames) - lookback)
    if mounted[-1][0] < cutoff_idx:
        result.reason = (
            f"Last solid tail read is outside the last {lookback} frames"
        )
        return result

    # ── Vote the block ────────────────────────────────────────────────────
    result.block = _vote_block(frames, block_names)
    log.info("Block vote: %s", result.block)

    # ── Resolve the boundary value (directly or reconstructed) ───────────
    tail_wh, note = _resolve_boundary_tail(frames, tail_names, mounted,
                                           gate_min_conf)
    if tail_wh is None:
        result.reason = "Boundary value not resolvable (empty Z, no fitting reconstruction)"
        return result

    wh = _compose_wh(result.block, block_names, tail_wh)
    if wh is None:
        result.reason = "Block vote incomplete"
        return result

    result.wh, result.note = wh, note
    return result


# ---------------------------------------------------------------------------
# Main flow (input/output around the core)
# ---------------------------------------------------------------------------

def consolidate() -> None:
    from tick import tick  # camera/GPIO, live path only

    now = datetime.now(timezone.utc)
    boundary = _floor_to_quarter(now)
    ts_folder = _fmt_folder(boundary)
    ts_entry = _fmt_entry(boundary)

    log.info("consolidate() start - boundary %s", ts_entry)

    # ── Force boundary frame + boundary photo ────────────────────────────
    tick(keep_photo=True)

    # ── Load the buffer (whole ring buffer, spans ~2 windows) ────────────
    frames = _load_frames()
    if not frames:
        log.warning("Buffer empty - no entry written.")
        return
    log.info("Buffer: %d frames available.", len(frames))

    # ── Compute the value (pure core) ────────────────────────────────────
    result = compute_value(frames)
    if result.wh is None:
        log.warning("%s - no entry written.", result.reason)
        return
    wh_int, note = result.wh, result.note

    log.info(
        "Final value: %d Wh (%.1f kWh)%s", wh_int, wh_int / 1000,
        f"  note: {note}" if note else "",
    )

    # ── Previous entry + plausibility ────────────────────────────────────
    previous_folder, previous_entry = _get_previous_entry()  # before makedirs()!
    last_plausible_entry = _get_last_plausible_entry()
    plausible = _check_plausibility(wh_int, ts_entry, last_plausible_entry)
    log.info("Plausible: %s", plausible)

    # ── Write ─────────────────────────────────────────────────────────────
    entry_dir = os.path.join(DATA_DIR, ts_folder)
    os.makedirs(entry_dir, exist_ok=True)

    entry_file = _write_entry(entry_dir, ts_entry, wh_int, plausible, note)
    log.info("Entry written: %s", entry_file)

    # ── Correct the previous entry with the frames available now ─────────
    previous_overwritten = _maybe_overwrite_previous(
        frames, result.tail_names, result.mounted, result.block,
        result.block_names, previous_folder, previous_entry,
    )

    _git_commit_push(ts_entry, entry_dir, previous_folder, previous_overwritten)
    log.info("Committed and pushed: %s", ts_entry)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    from tick import _acquire_lock

    lock = _acquire_lock()
    if lock is None:
        log.info("Lock taken - consolidate still running. Exiting.")
        sys.exit(0)

    try:
        consolidate()
    except Exception as e:
        log.exception("Unexpected error in consolidate(): %s", e)
        sys.exit(1)
    finally:
        lock.close()
