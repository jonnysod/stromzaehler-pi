#!/usr/bin/env python3
"""
Calibration helper: how does the OCR read change when a box is trimmed
from the top or from the bottom?

For every box in BOXES, SCAN_STEPS variants are read. Variant k removes
k * SCAN_STEP_PX from one edge, the opposite edge stays fixed:
  top    -> y + cut, h - cut   (bottom edge fixed)
  bottom -> y,       h - cut   (top edge fixed)
The variants come from read_box_variants() in boxen.py (box cropped once,
variants cut from that crop, then level/pad/negate + ocr_tif as in the
live path), so the read matches production and the multi-crop replay.

Output:
  console                 - per box: cut, height, char, confidence
  <name>_scan_<side>.png  - per box one column: the positive full box (like
                            _boxen.png), enlarged, with a line at every
                            variant's moving edge and its read 'char (conf)'
                            to the right of that line

With rot != 0 the full box is rotated once and the variants are cut from
it, so the drawn lines match the actual crop edges.

The boxes are moved onto the photo via its anchor, like in production;
--no-anchor-calculation uses BOXES unmoved (see boxen_test.py).

Each box is read with its live psm (its "psm" key in BOXES, else PSM);
--psm forces one mode for all scanned boxes, --box scans only some boxes.

Usage:
    python3 boxen_scan.py foto.jpg            # trim from the top (default)
    python3 boxen_scan.py foto.jpg --bottom   # trim from the bottom
    python3 boxen_scan.py foto.jpg --box d4 Z --psm 8
    python3 boxen_scan.py foto.jpg --no-anchor-calculation
"""

import argparse
import os
import subprocess
import sys

from boxen import BOXES, MAGICK, PSM, TMP, crop_box, read_box_variants
from boxen_test import FONT, boxes_for

SCAN_STEPS = 10     # variants per box, k = 0 .. SCAN_STEPS-1
SCAN_STEP_PX = 10   # moving edge shifts by this much per step

SCALE = 2           # enlargement of the column image (10 px -> 20 px)
LABEL_W = 110       # px reserved right of the box for the labels
HEADER_H = 30       # px above the box for the box name
POINTSIZE = 15      # must fit into SCAN_STEP_PX * SCALE line spacing


def scan_box(src, b, side):
    """Returns [(cut, h, char, conf), ...] for all variants of box b,
    cut 0 (the untrimmed box) first."""
    variants = read_box_variants(
        src, b, step=SCAN_STEP_PX, steps=SCAN_STEPS, sides=(side,)
    )
    return [(cut, b["h"] - cut, char, conf) for _side, cut, char, conf in variants]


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
                "-annotate", "+6+4", f"{b['name']}  psm {b.get('psm', PSM)}",
                "-pointsize", str(POINTSIZE)]
        for cut, _h, char, conf in reads:
            y = edge_y(b, cut, side)
            y = y + 1 if side == "top" else y - POINTSIZE - 4
            cmd += ["-annotate", f"+{box_w + 10}+{y}", f"{char or '?'} ({conf})"]
    cmd.append(out)
    subprocess.run(cmd, check=True)
    os.remove(raw)


def main():
    names = [b["name"] for b in BOXES]
    p = argparse.ArgumentParser(
        description="Read every box trimmed step by step from the top or bottom.")
    p.add_argument("foto", help="photo to scan")
    p.add_argument("--bottom", action="store_true",
                   help="trim from the bottom (default: from the top)")
    p.add_argument("--box", nargs="+", choices=names, metavar="NAME",
                   help=f"scan only these boxes, e.g. --box d4 Z (default: all of {' '.join(names)})")
    p.add_argument("--psm", choices=["8", "10"],
                   help="force this Tesseract psm for all scanned boxes "
                        "(default: each box's live psm)")
    p.add_argument("--no-anchor-calculation", action="store_true",
                   help="read BOXES unmoved instead of moving them via the anchor")
    a = p.parse_args()

    src = a.foto
    if not os.path.isfile(src):
        print(f"File not found: {src}")
        sys.exit(1)
    side = "bottom" if a.bottom else "top"

    base = os.path.splitext(os.path.basename(src))[0]
    out_png = f"{base}_scan_{side}" + (f"_psm{a.psm}" if a.psm else "") + ".png"

    boxes, _anchor = boxes_for(src, a.no_anchor_calculation)
    if a.box:
        boxes = [b for b in boxes if b["name"] in a.box]
    if a.psm:
        boxes = [{**b, "psm": a.psm} for b in boxes]

    columns = []
    for b in boxes:
        reads = scan_box(src, b, side)

        print(f"\n{b['name']}  (x={b['x']}, y={b['y']}, h={b['h']}, trim from {side}, "
              f"psm {b.get('psm', PSM)})")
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
