#!/usr/bin/env python3
"""
Measure min/max brightness per box and suggest `level` strings for BOXES.

Uses BOXES and crop_box() from boxen.py, so it measures exactly the region
the OCR sees (including rotation).

Usage:
    python3 measure_levels.py foto.jpg
"""

import os
import subprocess
import sys

from boxen import BOXES, MAGICK, TMP, crop_box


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
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    src = sys.argv[1]
    if not os.path.isfile(src):
        sys.exit(f"file not found: {src}")

    print(f"Photo: {src}\n")
    print(f"  {'box':<4} {'min%':>6} {'max%':>6}   level")
    results = []
    for b in BOXES:
        lo, hi = measure(src, b)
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
