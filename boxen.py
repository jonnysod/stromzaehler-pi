#!/usr/bin/env python3
"""
Single source of truth for box calibration and digit OCR.

Exports:
  BOXES         - calibrated box definitions (7 digits)
  REF_ANCHOR    - anchor of the photo BOXES were calibrated on
  ANCHOR_VERSION - bump when find_anchor changes (cache keys)
  MAGICK        - ImageMagick binary ('magick' on Mac, 'convert' on Pi)
  TMP           - platform-safe temp dir (not hardcoded /tmp)
  PAD           - uniform black quiet-zone border (px) added before OCR
  AnchorError   - raised when the meter can't be located in a photo
  find_anchor() - photo -> where the meter sits (point, tilt, scale)
  place_boxes() - anchor -> BOXES moved onto that photo
  locate_boxes() - photo -> (boxes for this photo, anchor); find + place + check
  crop_box()    - canonical crop + rotate around box center
  box_corners() - the 4 photo corners of a (rotated) box, as crop_box reads it
  process_box() - crop + level + pad + negate -> OCR-ready TIFF (shared)
  ocr_tif()     - Tesseract on a TIFF -> (char, confidence)  (shared)
  read_boxes()  - photo -> {boxname: (char, confidence)}
  read_box_variants() - multi-crop: one box trimmed from top/bottom in steps
                        -> [(side, cut, char, confidence), ...]
  select_max_conf()   - variants -> (char, confidence), rule v1
"""
import math
import os
import shutil
import subprocess
import tempfile

import numpy as np

# ---------------------------------------------------------------------------
# Box calibration (single edit point)
# ---------------------------------------------------------------------------
# Coords: full-image, like ImageMagick -crop WxH+X+Y.
#   d1-d6 = six black digits (whole kWh, left -> right)
#   Z     = red tenths digit (0.1 kWh = 100 Wh)
#
# level: None   -> -auto-level
#        string -> -level <string>, e.g. "3%,38%"
# rot:   rotation around box center BEFORE crop. Positive = CCW.
# ---------------------------------------------------------------------------
BOXES = [
    {"name": "d1", "x":  134, "y": 568, "w": 155, "h": 256, "level": None, "rot": 0},
    {"name": "d2", "x":  371, "y": 566, "w": 155, "h": 260, "level": None, "rot": 0},
    {"name": "d3", "x":  609, "y": 566, "w": 160, "h": 265, "level": None, "rot": 0, "psm": "10"},
    {"name": "d4", "x":  858, "y": 566, "w": 158, "h": 270, "level": None, "rot": 0, "psm": "10"},
    {"name": "d5", "x":  1100, "y": 567, "w": 149, "h": 265, "level": None, "rot": 0, "psm": "10"},
    {"name": "d6", "x": 1338, "y": 565, "w": 144, "h": 270, "level": None, "rot": 0, "psm": "10"},
    {"name": "Z",  "x": 1590, "y": 559, "w": 122, "h": 271, "level": None, "rot": 0, "psm": "10"},
]

# Anchor of the photo BOXES were calibrated on (see find_anchor). BOXES and
# REF_ANCHOR belong together: BOXES say where the digits sit in THAT photo,
# REF_ANCHOR says where the meter sat in it. Every photo measures its own
# anchor and the boxes are moved by the difference (locate_boxes), so a
# camera that shifted a bit needs no recalibration.
# After calibrating BOXES on a new photo: boxen_anchor.py <photo> --anchor-only
#   x, y   : left edge of the white Z frame, on the band's top edge (px)
#   angle  : tilt of the band, degrees, positive = clockwise on screen
#   band   : band height (px) = scale reference
# Reference photo: serie-20261115/20261116T145001Z.jpg
REF_ANCHOR = {"x": 1552.8, "y": 466.4, "angle": 0.42, "band": 452.0}

# ---------------------------------------------------------------------------
# Platform / OCR constants
# ---------------------------------------------------------------------------

# IM7 (magick) on Mac via brew, IM6 (convert) on the Pi.
MAGICK = "magick" if shutil.which("magick") else "convert"

# Don't hardcode /tmp: on macOS it's blocked for Homebrew binaries.
# tempfile picks $TMPDIR (Pi: /tmp, Mac: ~/...).
TMP = tempfile.gettempdir()

# Uniform black quiet-zone border (px) added around every box before OCR.
# psm-8 locates the digit blob itself, so no per-box tuning is needed - one
# value reliably separates an edge-filling digit (d1) from the crop border.
# Set 0 to disable. Verify on raw crops via DEBUG_BOX_CROPS if retuning.
PAD = 40

# Default Tesseract page-segmentation mode. psm-8 ('single word') locates the
# digit blob itself instead of assuming a centered glyph (psm-10), which drops
# edge-filling digits. Needs PAD to avoid confident misreads.
# A box can override it with its own "psm" key: psm-8 often finds no word in
# the narrow '1' (or reads it as 7), psm-10 reads it; d1/d2 read better with 8.
PSM = "8"


# ---------------------------------------------------------------------------
# Canonical crop + rotate
# ---------------------------------------------------------------------------

def crop_box(src, b, out):
    """Crop box b from src into out.

    With rot != 0 the photo is rotated around the box center and only the box
    itself is rendered (distort viewport), in one step: no helper region that
    could reach past the photo edge. Pixels outside the photo come out black.
    Positive rot = CCW.
    """
    rot = b.get("rot", 0)
    if not rot:
        subprocess.run(
            [MAGICK, src, "-crop", f"{b['w']}x{b['h']}+{b['x']}+{b['y']}",
             "+repage", out],
            check=True,
        )
        return

    # SRT with an explicit center keeps the photo's coordinate frame, so the
    # viewport is simply the box. Center x + w//2 (not w/2) matches the
    # earlier crop-square-then-rotate version pixel for pixel.
    cx, cy = b["x"] + b["w"] // 2, b["y"] + b["h"] // 2
    subprocess.run(
        [
            MAGICK, src,
            "-virtual-pixel", "black",
            "-set", "option:distort:viewport",
            f"{b['w']}x{b['h']}+{b['x']}+{b['y']}",
            # SRT positive = CW -> negate for CCW
            "-distort", "SRT", f"{cx},{cy} 1 {-rot}",
            "+repage",
            out,
        ],
        check=True,
    )


# ---------------------------------------------------------------------------
# Anchor: where does the meter sit in this photo?
# ---------------------------------------------------------------------------
# The camera shifts a little now and then (tape mount, re-mounting). Instead
# of recalibrating BOXES, every photo locates two features that are always in
# the picture and have strong contrast:
#   1. top and bottom edge of the dark digit band -> tilt, y, scale (height)
#   2. left edge of the white frame around Z      -> x
# Only relative measures are used (edges, local prominence), no absolute gray
# levels, so uneven IR lighting and haze don't throw it off.
#
# Values marked "x band" are fractions of the measured band height and scale
# with the camera distance. Values in px are tied to the capture resolution.

# Bump whenever find_anchor's result can change, so caches keyed on it
# (replay_consolidate.py) re-read instead of serving reads from old boxes.
ANCHOR_VERSION = 2   # 2: crop_box via distort viewport, box-corner bounds check

_EDGE_STRIPS = 16           # vertical strips across the image for the edge fit
_EDGE_MARGIN = 0.05         # x image width: skipped on each side (dark corners)
_EDGE_SIGMA = 4.0           # px, smoothing of a strip's row profile
_EDGE_MIN_BAND = 0.15       # x image height: bottom edge at least this far below top
_EDGE_OUTLIER = 4.0         # px off the fitted line -> strip ignored
_EDGE_MIN_STRIPS = 8        # fewer strips left on a line -> no anchor
_EDGE_MAX_SKEW = 1.0        # degrees: top and bottom edge must be this parallel

_FRAME_INSET = 0.1          # x band: rows used for the frame search start/end this far inside
_FRAME_PCT = 10             # per-column percentile: high only where (almost) all rows are bright
_FRAME_LEFT = (0.27, 0.13)  # x band: left neighbourhood a frame column is compared to
_FRAME_PROMINENCE = 0.5     # x (brightest - median column): how much brighter than the left
_FRAME_REFINE = 0.05        # x band: window for the sub-pixel edge position

ANCHOR_MAX_SCALE_DEV = 0.10  # band height may differ from REF_ANCHOR by this fraction
ANCHOR_MAX_ANGLE_DEV = 3.0   # degrees of tilt difference to REF_ANCHOR
ROT_STEP = 0.1               # moved box rot is rounded to this many degrees


class AnchorError(Exception):
    """The meter could not be located, or the result is implausible.
    Reading with unmoved boxes would give systematic misreads, so callers
    skip the photo instead."""


def _load_gray(path):
    """Photo -> 2-D float32 array of gray values (0..255), via ImageMagick."""
    data = subprocess.run(
        [MAGICK, path, "-colorspace", "Gray", "-depth", "8", "pgm:-"],
        capture_output=True, check=True,
    ).stdout
    # PGM header: 'P5' width height maxval, whitespace separated, then one
    # whitespace byte and the raster.
    tokens, i = [], 0
    while len(tokens) < 4:
        while data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            i = data.index(b"\n", i)
            continue
        j = i
        while not data[j:j + 1].isspace():
            j += 1
        tokens.append(data[i:j])
        i = j
    w, h = int(tokens[1]), int(tokens[2])
    return np.frombuffer(data, np.uint8, w * h, i + 1).reshape(h, w).astype(np.float32)


def _smooth(v, sigma):
    r = max(1, int(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    padded = np.pad(v, r, mode="edge")
    return np.convolve(padded, k / k.sum(), mode="valid")


def _subpixel(d, i):
    """Offset of the true extremum next to index i (parabola through 3 points)."""
    if 0 < i < len(d) - 1:
        den = d[i - 1] - 2 * d[i] + d[i + 1]
        if den:
            return 0.5 * (d[i - 1] - d[i + 1]) / den
    return 0.0


def _robust_line(xs, ys, what):
    """Line y = m*x + c through the strip measurements, outliers dropped.

    Theil-Sen (median of pairwise slopes) for the first guess, so a few
    strips that caught the wrong edge don't tilt it; then least squares on
    the strips within _EDGE_OUTLIER px of that guess."""
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    i, j = np.triu_indices(len(xs), 1)
    m = np.median((ys[j] - ys[i]) / (xs[j] - xs[i]))
    c = np.median(ys - m * xs)
    keep = np.abs(ys - (m * xs + c)) <= _EDGE_OUTLIER
    if keep.sum() < _EDGE_MIN_STRIPS:
        raise AnchorError(f"{what}: only {keep.sum()}/{len(xs)} strips agree")
    m, c = np.polyfit(xs[keep], ys[keep], 1)
    return m, c


def _band_edges(img):
    """Top and bottom edge of the digit band as lines (m, c), y = m*x + c."""
    h, w = img.shape
    gap = int(h * _EDGE_MIN_BAND)
    bounds = np.linspace(w * _EDGE_MARGIN, w * (1 - _EDGE_MARGIN),
                         _EDGE_STRIPS + 1).astype(int)
    xs, tops, bots = [], [], []
    for a, b in zip(bounds[:-1], bounds[1:]):
        d = np.gradient(_smooth(img[:, a:b].mean(axis=1), _EDGE_SIGMA))
        t = int(np.argmin(d[:h - gap]))              # bright -> dark going down
        bt = t + gap + int(np.argmax(d[t + gap:]))   # dark -> bright below it
        xs.append((a + b) / 2)
        tops.append(t + _subpixel(d, t))
        bots.append(bt + _subpixel(d, bt))
    top = _robust_line(xs, tops, "band top edge")
    bot = _robust_line(xs, bots, "band bottom edge")
    skew = abs(math.degrees(math.atan(top[0]) - math.atan(bot[0])))
    if skew > _EDGE_MAX_SKEW:
        raise AnchorError(f"band edges not parallel ({skew:.1f} deg)")
    return top, bot


def _frame_edge(img, top, bot):
    """x of the left edge of the white Z frame.

    Inside the band, the frame is the first place where a column is bright
    over (almost) its whole height: digits are bright only in part of the
    window, with black above and below. A low percentile per column keeps
    exactly that; the frame then stands out against its left neighbourhood.
    """
    h, w = img.shape
    xs = np.array([0, w - 1])
    tops, bots = np.polyval(top, xs), np.polyval(bot, xs)
    band = float(np.mean(bots - tops))
    y0 = int(tops.max() + _FRAME_INSET * band)
    y1 = int(bots.min() - _FRAME_INSET * band)
    if y1 - y0 < 10:
        raise AnchorError("band too thin or too tilted for the frame search")
    rows = img[y0:y1]
    k = rows.shape[0] * _FRAME_PCT // 100
    p = _smooth(np.partition(rows, k, axis=0)[k], 2)

    far, near = int(_FRAME_LEFT[0] * band), int(_FRAME_LEFT[1] * band)
    csum = np.concatenate([[0.0], np.cumsum(p)])
    x = np.arange(far, w)
    left = (csum[x - near] - csum[x - far]) / (far - near)
    threshold = _FRAME_PROMINENCE * (p.max() - np.median(p))
    hits = np.nonzero(p[far:] - left > threshold)[0]
    if not len(hits):
        raise AnchorError("white Z frame not found")
    x0 = int(hits[0]) + far

    # Sub-pixel: where the profile crosses halfway between the dark left
    # neighbourhood and the bright frame.
    r = max(2, int(_FRAME_REFINE * band))
    mid = (left[x0 - far] + p[x0:x0 + r].max()) / 2
    for xi in range(max(1, x0 - r), min(w, x0 + r)):
        if p[xi - 1] < mid <= p[xi]:
            return float(xi - 1 + (mid - p[xi - 1]) / (p[xi] - p[xi - 1]))
    return float(x0)


def find_anchor(foto_path):
    """Where the meter sits in this photo.

    Returns {"x", "y", "angle", "band", "img_w", "img_h"}:
      x, y   - left edge of the white Z frame, on the band's top edge (px)
      angle  - band tilt, degrees, positive = clockwise on screen
               (same sense as a box's rot)
      band   - band height at x (px), the scale reference
      img_w, img_h - photo size
    Raises AnchorError if a feature isn't found.
    """
    img = _load_gray(foto_path)
    top, bot = _band_edges(img)
    x = _frame_edge(img, top, bot)
    y = float(np.polyval(top, x))
    return {
        "x": x, "y": y,
        "angle": math.degrees((math.atan(top[0]) + math.atan(bot[0])) / 2),
        "band": float(np.polyval(bot, x)) - y,
        "img_w": img.shape[1], "img_h": img.shape[0],
    }


def place_boxes(anchor, boxes=None, ref=None):
    """Move boxes calibrated at `ref` onto a photo whose anchor is `anchor`.

    Each box center keeps its position relative to the anchor point, turned
    by the tilt difference and scaled by the band height ratio. w and h only
    scale (1.00 while the camera distance stays the same), rot gets the tilt
    difference added. Defaults: BOXES and REF_ANCHOR.
    Returns new box dicts; the inputs are not changed.
    """
    boxes = BOXES if boxes is None else boxes
    ref = REF_ANCHOR if ref is None else ref
    s = anchor["band"] / ref["band"]
    da = anchor["angle"] - ref["angle"]
    cos, sin = math.cos(math.radians(da)), math.sin(math.radians(da))
    placed = []
    for b in boxes:
        dx = b["x"] + b["w"] / 2 - ref["x"]
        dy = b["y"] + b["h"] / 2 - ref["y"]
        cx = anchor["x"] + s * (dx * cos - dy * sin)
        cy = anchor["y"] + s * (dx * sin + dy * cos)
        w, h = round(b["w"] * s), round(b["h"] * s)
        rot = round(round((b.get("rot", 0) + da) / ROT_STEP) * ROT_STEP, 2)
        placed.append({**b, "x": round(cx - w / 2), "y": round(cy - h / 2),
                       "w": w, "h": h, "rot": rot if rot else 0})
    return placed


def check_anchor(anchor, ref=None):
    """Raise AnchorError if the anchor is too far from REF_ANCHOR to trust."""
    ref = REF_ANCHOR if ref is None else ref
    scale = anchor["band"] / ref["band"]
    if abs(scale - 1) > ANCHOR_MAX_SCALE_DEV:
        raise AnchorError(f"band height {anchor['band']:.0f} px vs {ref['band']:.0f} "
                          f"in REF_ANCHOR (scale {scale:.2f})")
    da = anchor["angle"] - ref["angle"]
    if abs(da) > ANCHOR_MAX_ANGLE_DEV:
        raise AnchorError(f"tilt differs by {da:+.1f} deg from REF_ANCHOR")


def box_corners(b):
    """The 4 corners of box b in the photo (screen coords, y down), rotated
    like crop_box reads it: a positive rot box is turned clockwise around
    its center. Shared with boxen_test.py's overlay."""
    cx, cy = b["x"] + b["w"] // 2, b["y"] + b["h"] // 2
    a = math.radians(b.get("rot", 0))
    cos, sin = math.cos(a), math.sin(a)
    return [
        (cx + dx * cos - dy * sin, cy + dx * sin + dy * cos)
        for dx, dy in ((b["x"] - cx, b["y"] - cy),
                       (b["x"] + b["w"] - cx, b["y"] - cy),
                       (b["x"] + b["w"] - cx, b["y"] + b["h"] - cy),
                       (b["x"] - cx, b["y"] + b["h"] - cy))
    ]


def check_boxes(boxes, img_w, img_h):
    """Raise AnchorError if a box (with its rotation) reaches outside the
    photo. crop_box would fill that part black, and an unrotated -crop would
    even be clipped and shift the digit."""
    for b in boxes:
        for x, y in box_corners(b):
            if x < 0 or y < 0 or x > img_w or y > img_h:
                raise AnchorError(f"box {b['name']} would reach outside the photo")


def locate_boxes(foto_path):
    """Boxes for this photo: find its anchor, check it, move BOXES onto it.

    Returns (boxes, anchor). Raises AnchorError when the photo can't be
    trusted; then no box is read at all (an empty read hurts less than a
    systematic misread).
    """
    anchor = find_anchor(foto_path)
    check_anchor(anchor)
    boxes = place_boxes(anchor)
    check_boxes(boxes, anchor["img_w"], anchor["img_h"])
    return boxes, anchor


def anchor_shift(anchor, ref=None):
    """One line: how far this photo's meter sits from REF_ANCHOR."""
    ref = REF_ANCHOR if ref is None else ref
    return (f"dx={anchor['x'] - ref['x']:+.1f} dy={anchor['y'] - ref['y']:+.1f} "
            f"rot={anchor['angle'] - ref['angle']:+.2f}° "
            f"scale={anchor['band'] / ref['band']:.3f}")


# ---------------------------------------------------------------------------
# OCR pipeline (shared with boxen_test.py)
# ---------------------------------------------------------------------------

def process_box(foto_path, box, tmp_dir):
    """Crop + rotate + level + pad + negate + grayscale -> 8-bit TIFF.

    Order matters:
      - pad AFTER level: pure black must not pin -auto-level's min to 0.
      - pad BEFORE negate: the black border flips to white and becomes the
        quiet zone the digit blob needs to sit clear of the crop border.

    Returns the path to the generated TIFF.
    """
    raw = os.path.join(tmp_dir, f"{box['name']}_raw.png")
    crop_box(foto_path, box, raw)

    out_path = os.path.join(tmp_dir, f"{box['name']}.tif")
    _finish_tif(raw, box.get("level"), out_path)
    os.unlink(raw)
    return out_path


def _finish_tif(raw, level, out_path, trim=None):
    """level + pad + negate + grayscale on an already cropped box image.

    trim: optional ImageMagick geometry 'WxH+X+Y', applied to `raw` first.
    Lets multi-crop cut variants from one box crop instead of decoding the
    full photo again for every variant. Level runs AFTER the trim, so each
    variant is leveled on what it actually contains.
    """
    args = [MAGICK, raw]
    if trim:
        args += ["-crop", trim, "+repage"]
    args += ["-level", level] if level is not None else ["-auto-level"]
    if PAD:
        args += ["-bordercolor", "black", "-border", str(PAD)]
    args += ["-negate", "-colorspace", "Gray", "-depth", "8", "-strip"]
    args.append(out_path)
    subprocess.run(
        args, check=True,
        capture_output=True, encoding="utf-8", errors="replace",
    )


def ocr_tif(tif_path, psm=PSM):
    """Tesseract on the TIFF; returns (char, confidence).

    Shared by the live path (read_boxes) and the calibration tool, so both
    read identically. psm is overridable only for calibration experiments;
    the live default is PSM. Confidence is a weight, not a gate: correct reads
    are often low-confidence when blurry, misreads mostly 0. Empty = ("", 0).
    """
    result = subprocess.run(
        [
            "tesseract", tif_path, "stdout",
            "--psm", str(psm),
            "-c", "tessedit_char_whitelist=0123456789",
            "tsv",
        ],
        capture_output=True, encoding="utf-8", errors="replace",
    )

    best_char, best_conf = "", 0
    for line in result.stdout.strip().splitlines()[1:]:  # line 0 = TSV header
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        try:
            # Tesseract 5.x emits float conf strings ("96.72") in tsv; older
            # builds (e.g. on the Pi) emit ints. float() first handles both.
            conf = int(float(parts[10]))
        except ValueError:
            continue
        if conf < 0:
            continue
        text = parts[11].strip() if len(parts) > 11 else ""
        if text and text in "0123456789" and conf > best_conf:
            best_char, best_conf = text, conf

    return best_char, best_conf


def read_boxes(foto_path, debug_label=None, debug_dir=None, boxes=None):
    """Read all 7 boxes from the photo.

    Params:
      foto_path   - path to the full original photo (JPG)
      boxes       - boxes to read; None = locate_boxes(foto_path), i.e.
                    BOXES moved onto this photo (raises AnchorError if the
                    meter can't be located). Pass BOXES to read them unmoved.
      debug_label - basic-format timestamp prefix, e.g. '20260625T143001Z'.
                    With debug_dir set, the leveled TIFF (exactly what
                    Tesseract saw) is copied to
                    {debug_dir}/{debug_label}_{boxname}.tif.
      debug_dir   - target dir for debug TIFFs; must exist.

    Returns:
      {boxname: (char, confidence)}
        char : "0".."9" or "" (empty is a valid state)
        conf : 0..100; 0 when empty

    Temp files are always cleaned up. Debug copies stay (retention via
    systemd-tmpfiles, not in code).
    """
    if boxes is None:
        boxes, _anchor = locate_boxes(foto_path)
    results = {}
    with tempfile.TemporaryDirectory(dir=TMP) as tmp_dir:
        for box in boxes:
            tif_path = process_box(foto_path, box, tmp_dir)
            results[box["name"]] = ocr_tif(tif_path, box.get("psm", PSM))
            if debug_label and debug_dir:
                dst = os.path.join(debug_dir, f"{debug_label}_{box['name']}.tif")
                shutil.copy2(tif_path, dst)
    return results


# ---------------------------------------------------------------------------
# Multi-crop: read one box in several trimmed variants
# ---------------------------------------------------------------------------

def read_box_variants(foto_path, box, step=10, steps=10, sides=("top", "bottom")):
    """Read box in variants trimmed from the top and/or bottom edge.

    The box is cropped (and rotated) from the photo ONCE; every variant is
    cut from that small crop, then leveled, padded, negated and read like
    in the live path (_finish_tif + ocr_tif).

    Variant k (k = 1 .. steps-1) removes k * step px from one edge:
      top    -> rows cut..h     (bottom edge fixed)
      bottom -> rows 0..h-cut   (top edge fixed)
    The untrimmed box (cut 0) is read once, as side 'full'.

    Returns:
      [(side, cut, char, conf), ...]  side in 'full' | 'top' | 'bottom',
      'full' first, then each side in ascending cut. Variants that would
      leave no rows are skipped.
    """
    reads = []
    with tempfile.TemporaryDirectory(dir=TMP) as tmp_dir:
        raw = os.path.join(tmp_dir, "raw.png")
        crop_box(foto_path, box, raw)
        tif = os.path.join(tmp_dir, "variant.tif")
        w, h = box["w"], box["h"]

        def read(side, cut, trim):
            _finish_tif(raw, box.get("level"), tif, trim=trim)
            char, conf = ocr_tif(tif, box.get("psm", PSM))
            reads.append((side, cut, char, conf))

        read("full", 0, None)
        for side in sides:
            for k in range(1, steps):
                cut = k * step
                if h - cut <= 0:
                    break
                y = cut if side == "top" else 0
                read(side, cut, f"{w}x{h - cut}+0+{y}")
    return reads


def select_max_conf(variants):
    """Rule v1: the read with the highest confidence wins.

    variants: [(side, cut, char, conf), ...] from read_box_variants().
    Empty reads never win. Ties go to the earlier variant ('full' first).
    Returns (char, conf), ("", 0) if every variant read empty.
    """
    best_char, best_conf = "", 0
    for _side, _cut, char, conf in variants:
        if char and conf > best_conf:
            best_char, best_conf = char, conf
    return best_char, best_conf
