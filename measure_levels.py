#!/usr/bin/env python3
"""
Measure min/max brightness per box and suggest `level` strings for BOXES.

Uses BOXES and crop_box() from boxen.py, so it measures exactly the region
the OCR sees (including rotation).

Like boxen_test.py, the boxes are first moved onto the photo via its anchor;
--no-anchor-calculation measures BOXES unmoved. The printed entries always
carry the UNMOVED BOXES coordinates (only level is new), so they stay valid
together with REF_ANCHOR.

Usage:
    python3 measure_levels.py foto.jpg [--no-anchor-calculation]
"""

import os
import subprocess
import sys

from boxen import BOXES, MAGICK, TMP, crop_box
from boxen_test import boxes_for


def measure(src, b):
    """Return (min%, max%) gray level of box b in src."""
    tmp = os.path.join(TMP, f"measure_{b['name']}.png")
    try:
        crop_box(src, b, tmp)
        r = subprocess.run(
            [MAGICK, tmp, "-colorspace", "Gray",
             "-format", "%[fx:100*minima] %[fx:100*maxima]", "info:"],
            capture_output=True, text=True, check=True,
        )
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    lo, hi = (float(v) for v in r.stdout.split())
    return lo, hi


def main():
    opts = sys.argv[2:]
    if len(sys.argv) < 2 or any(a != "--no-anchor-calculation" for a in opts):
        sys.exit(__doc__)
    src = sys.argv[1]
    if not os.path.isfile(src):
        sys.exit(f"file not found: {src}")

    print(f"Photo: {src}")
    boxes, _anchor = boxes_for(src, "--no-anchor-calculation" in opts)
    print()
    print(f"  {'box':<4} {'min%':>6} {'max%':>6}   level")
    results = []
    for b, placed in zip(BOXES, boxes):
        lo, hi = measure(src, placed)
        level = f"{lo:.0f}%,{hi:.0f}%"
        results.append((b, level))
        print(f"  {b['name']:<4} {lo:>6.1f} {hi:>6.1f}   \"{level}\"")

    print("\nBOXES entries with measured level (paste into boxen.py):\n")
    for b, level in results:
        print(f'    {{"name": "{b["name"]}", "x": {b["x"]}, "y": {b["y"]}, '
              f'"w": {b["w"]}, "h": {b["h"]}, "level": "{level}", '
              f'"rot": {b.get("rot", 0)}}},')


if __name__ == "__main__":
    main()
