#!/usr/bin/env python3
"""
Calibration helper: how does the OCR read change when a box is trimmed
from the top or from the bottom?

For every box in BOXES, SCAN_STEPS variants are read. Variant k removes
k * SCAN_STEP_PX from one edge, the opposite edge stays fixed:
  top    -> y + cut, h - cut   (bottom edge fixed)
  bottom -> y,       h - cut   (top edge fixed)
Each variant goes through the live pipeline (process_box + ocr_tif from
boxen.py), so the read matches production.

Output:
  console                 - per box: cut, height, char, confidence
  <name>_scan_<side>.png  - per box one column: the positive full box (like
                            _boxen.png), enlarged, with a line at every
                            variant's moving edge and its read 'char (conf)'
                            to the right of that line

Note: with rot != 0, crop_box rotates around the center of each variant,
so the drawn lines only approximate the actual crop edges.

Usage:
    python3 boxen_scan.py foto.jpg            # trim from the top (default)
    python3 boxen_scan.py foto.jpg --bottom   # trim from the bottom
"""

import os
import subprocess
import sys

from boxen import BOXES, MAGICK, TMP, crop_box, process_box, ocr_tif
from boxen_test import FONT

SCAN_STEPS = 10     # variants per box, k = 0 .. SCAN_STEPS-1
SCAN_STEP_PX = 10   # moving edge shifts by this much per step

SCALE = 2           # enlargement of the column image (10 px -> 20 px)
LABEL_W = 110       # px reserved right of the box for the labels
HEADER_H = 30       # px above the box for the box name
POINTSIZE = 15      # must fit into SCAN_STEP_PX * SCALE line spacing


def variants(b, side):
    """Box b trimmed from `side` ('top'|'bottom') in SCAN_STEP_PX steps."""
    out = []
    for k in range(SCAN_STEPS):
        cut = k * SCAN_STEP_PX
        if b["h"] - cut <= 0:
            break
        if side == "top":
            v = dict(b, y=b["y"] + cut, h=b["h"] - cut)
        else:
            v = dict(b, h=b["h"] - cut)
        out.append((cut, v))
    return out


def scan_box(src, b, side):
    """Returns [(cut, h, char, conf), ...] for all variants of box b."""
    reads = []
    for cut, v in variants(b, side):
        tif = process_box(src, v, TMP)
        char, conf = ocr_tif(tif)
        os.remove(tif)
        reads.append((cut, v["h"], char, conf))
    return reads


def edge_y(b, cut, side):
    """Y of the moving edge in the column image (scaled, below the header)."""
    offset = cut if side == "top" else b["h"] - cut
    return HEADER_H + offset * SCALE


def make_column(src, b, reads, side, out):
    """Positive full box, enlarged, with a line + label per variant.

    Labels sit right of the box: below the line when trimming from the top,
    above the line when trimming from the bottom, so each label stays next
    to the part of the box its variant still contains.
    """
    raw = os.path.join(TMP, f"_scan_raw_{b['name']}.png")
    crop_box(src, b, raw)

    level = ["-auto-level"] if b["level"] is None else ["-level", b["level"]]
    box_w = b["w"] * SCALE
    cmd = [
        MAGICK, raw, "-colorspace", "Gray", *level,
        "-resize", f"{SCALE * 100}%", "-colorspace", "sRGB",
        "-background", "#222222",
        "-gravity", "East", "-splice", f"{LABEL_W}x0",
        "-gravity", "North", "-splice", f"0x{HEADER_H}",
        "-gravity", "NorthWest",
        "-fill", "none", "-stroke", "#00ff66", "-strokewidth", "1",
    ]
    for cut, _h, _c, _conf in reads:
        y = edge_y(b, cut, side)
        cmd += ["-draw", f"line 0,{y} {box_w + 6},{y}"]
    if FONT:
        cmd += ["-stroke", "none", "-fill", "yellow", "-font", FONT,
                "-pointsize", str(POINTSIZE + 3),
                "-annotate", "+6+4", b["name"],
                "-pointsize", str(POINTSIZE)]
        for cut, _h, char, conf in reads:
            y = edge_y(b, cut, side)
            y = y + 1 if side == "top" else y - POINTSIZE - 4
            cmd += ["-annotate", f"+{box_w + 10}+{y}", f"{char or '?'} ({conf})"]
    cmd.append(out)
    subprocess.run(cmd, check=True)
    os.remove(raw)


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 boxen_scan.py <foto.jpg> [--bottom]")
        sys.exit(1)

    src = sys.argv[1]
    if not os.path.isfile(src):
        print(f"File not found: {src}")
        sys.exit(1)
    unknown = [a for a in sys.argv[2:] if a != "--bottom"]
    if unknown:
        print(f"Unknown option(s): {' '.join(unknown)}")
        sys.exit(1)
    side = "bottom" if "--bottom" in sys.argv[2:] else "top"

    base = os.path.splitext(os.path.basename(src))[0]
    out_png = f"{base}_scan_{side}.png"

    columns = []
    for b in BOXES:
        reads = scan_box(src, b, side)

        print(f"\n{b['name']}  (y={b['y']}, h={b['h']}, trim from {side})")
        print("   cut     h   char  conf")
        for cut, h, char, conf in reads:
            print(f"  {cut:4d}  {h:4d}   {char or '?':>4}  {conf:4d}")

        col = os.path.join(TMP, f"_scan_col_{b['name']}.png")
        make_column(src, b, reads, side, col)
        columns.append(col)

    subprocess.run([
        MAGICK, *columns, "-background", "#222222", "+append",
        "-bordercolor", "#222222", "-border", "6", "+repage", out_png,
    ], check=True)
    for c in columns:
        os.remove(c)
    print(f"\nwritten: {out_png}  ({SCAN_STEPS} variants per box, trim from {side})")


if __name__ == "__main__":
    main()
