#!/usr/bin/env python3
"""
Locate the meter in a photo and print BOXES + REF_ANCHOR for that photo,
ready to paste into boxen.py.

Production doesn't need this: every photo is located on its own
(locate_boxes), so a shifted camera is followed automatically. This tool
is for when you want the coordinates written out, e.g. to test with
--no-anchor-calculation, or to make a new photo the calibration reference.

Two modes:

  boxen_anchor.py foto.jpg
      Moves the current BOXES (calibrated at REF_ANCHOR) onto this photo and
      prints both blocks. Paste BOTH: BOXES and REF_ANCHOR belong together.
      New BOXES with the old REF_ANCHOR would move the boxes twice.

  boxen_anchor.py foto.jpg --anchor-only
      Prints only REF_ANCHOR for this photo. Use it after calibrating BOXES
      by hand on this photo (boxen_test.py --no-anchor-calculation): the
      boxes are already right there, only the matching anchor is missing.

The limits production applies (ANCHOR_MAX_SCALE_DEV, ANCHOR_MAX_ANGLE_DEV,
boxes inside the photo) only produce warnings here: after re-mounting the
camera a larger change can be intended.
"""

import os
import sys

from boxen import (BOXES, REF_ANCHOR, AnchorError, anchor_shift, check_anchor,
                   check_boxes, find_anchor, place_boxes)


def fmt_anchor(a):
    return (f'REF_ANCHOR = {{"x": {a["x"]:.1f}, "y": {a["y"]:.1f}, '
            f'"angle": {a["angle"]:.2f}, "band": {a["band"]:.1f}}}')


def fmt_box(b):
    level = "None" if b["level"] is None else f'"{b["level"]}"'
    name = f'"{b["name"]}",'
    return (f'    {{"name": {name:<5} "x": {b["x"]:>5}, "y": {b["y"]:>4}, '
            f'"w": {b["w"]:>4}, "h": {b["h"]:>4}, "level": {level}, "rot": {b["rot"]}}},')


def main():
    args = sys.argv[1:]
    paths = [a for a in args if not a.startswith("--")]
    opts = [a for a in args if a.startswith("--")]
    if len(paths) != 1 or any(o != "--anchor-only" for o in opts):
        sys.exit(__doc__)
    src = paths[0]
    if not os.path.isfile(src):
        sys.exit(f"File not found: {src}")

    try:
        anchor = find_anchor(src)
    except AnchorError as e:
        sys.exit(f"anchor: FAILED - {e}")

    print(f"Photo:  {src}")
    print(f"anchor: x={anchor['x']:.1f} y={anchor['y']:.1f} "
          f"angle={anchor['angle']:.2f}° band={anchor['band']:.1f}")
    print(f"vs REF_ANCHOR: {anchor_shift(anchor)}")

    warnings = []
    try:
        check_anchor(anchor)
    except AnchorError as e:
        warnings.append(f"production would reject this photo: {e}")

    if "--anchor-only" in opts:
        print("\nPaste into boxen.py (BOXES must be calibrated on THIS photo):\n")
        print(fmt_anchor(anchor))
    else:
        boxes = place_boxes(anchor)
        try:
            check_boxes(boxes, anchor["img_w"], anchor["img_h"])
        except AnchorError as e:
            warnings.append(str(e))
        print("\nPaste BOTH into boxen.py (replacing BOXES and REF_ANCHOR):\n")
        print("BOXES = [")
        for b in boxes:
            print(fmt_box(b))
        print("]\n")
        print(fmt_anchor(anchor))

    for w in warnings:
        print(f"\nWARNING: {w}")


if __name__ == "__main__":
    main()
