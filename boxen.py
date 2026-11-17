#!/usr/bin/env python3
"""
Single source of truth for box calibration and digit OCR.

Exports:
  BOXES         - calibrated box definitions (7 digits)
  MAGICK        - ImageMagick binary ('magick' on Mac, 'convert' on Pi)
  TMP           - platform-safe temp dir (not hardcoded /tmp)
  PAD           - uniform black quiet-zone border (px) added before OCR
  crop_box()    - canonical crop + rotate around box center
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
    {"name": "d3", "x":  609, "y": 566, "w": 160, "h": 265, "level": None, "rot": 0},
    {"name": "d4", "x":  858, "y": 566, "w": 158, "h": 270, "level": None, "rot": 0},
    {"name": "d5", "x":  1100, "y": 567, "w": 149, "h": 265, "level": None, "rot": 0},
    {"name": "d6", "x": 1338, "y": 565, "w": 144, "h": 270, "level": None, "rot": 0},
    {"name": "Z",  "x": 1590, "y": 559, "w": 122, "h": 271, "level": None, "rot": 0},
]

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
PSM = "8"


# ---------------------------------------------------------------------------
# Canonical crop + rotate
# ---------------------------------------------------------------------------

def crop_box(src, b, out):
    """Crop box b from src into out.

    With rot != 0 the full image is rotated generously around the box center
    before cropping, so no corner is lost to clipping. Positive rot = CCW.
    """
    rot = b.get("rot", 0)
    if not rot:
        subprocess.run(
            [MAGICK, src, "-crop", f"{b['w']}x{b['h']}+{b['x']}+{b['y']}",
             "+repage", out],
            check=True,
        )
        return

    # Crop a generous square around the center (half-diagonal margin) so no
    # corner is missing after rotation, rotate, then cut the real box.
    pad = int(math.hypot(b["w"], b["h"]) / 2) + 2
    cx, cy = b["x"] + b["w"] // 2, b["y"] + b["h"] // 2
    side = pad * 2
    bx, by = pad - b["w"] // 2, pad - b["h"] // 2
    subprocess.run(
        [
            MAGICK, src,
            "-crop", f"{side}x{side}+{cx - pad}+{cy - pad}", "+repage",
            "-virtual-pixel", "black",
            "-distort", "SRT", str(-rot),  # SRT positive = CW -> negate for CCW
            "+repage",
            "-crop", f"{b['w']}x{b['h']}+{bx}+{by}", "+repage",
            out,
        ],
        check=True,
    )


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


def read_boxes(foto_path, debug_label=None, debug_dir=None):
    """Read all 7 boxes from the photo.

    Params:
      foto_path   - path to the full original photo (JPG)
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
    results = {}
    with tempfile.TemporaryDirectory(dir=TMP) as tmp_dir:
        for box in BOXES:
            tif_path = process_box(foto_path, box, tmp_dir)
            results[box["name"]] = ocr_tif(tif_path)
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
            char, conf = ocr_tif(tif)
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
