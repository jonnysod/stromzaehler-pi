#!/usr/bin/env python3
"""
Calibration helper for digit segmentation.

Crops the individual digit boxes from a photo and produces:
  <name>_overlay.png  - photo with boxes drawn on it   (adjust placement)
  <name>_boxen.png    - boxes side by side, positive    (judge placement)
  <name>_ocr.png      - boxes negated + padded, labeled with the OCR read
                        (only with --ocr; exactly what Tesseract sees)

Workflow: run, look at the images, tweak BOXES, repeat until every digit
sits centered and complete in its box.

By default the boxes are moved onto the photo like in production
(locate_boxes: anchor of this photo vs REF_ANCHOR), and the overlay marks the
anchor point. With --no-anchor-calculation BOXES are used as they are -
that's the mode for calibrating BOXES on a new reference photo (afterwards:
boxen_anchor.py <photo> --anchor-only for the matching REF_ANCHOR).

Usage:
    python3 boxen_test.py foto.jpg          # placement images only
    python3 boxen_test.py foto.jpg --ocr    # + Tesseract read + OCR view
    python3 boxen_test.py foto.jpg --no-anchor-calculation   # BOXES unmoved
"""

import math
import os
import subprocess
import sys

from boxen import (BOXES, MAGICK, TMP, PSM as LIVE_PSM, AnchorError, anchor_shift,
                   crop_box, locate_boxes, ocr_tif, process_box)

# Overlay only: lifts the dark display field so the digits under the boxes
# are visible. Does NOT affect the boxes themselves.
DISPLAY_LEVEL = "0%,55%"

# Experiment knob: defaults to the live PSM so the calibration read matches
# production. Change only to try other modes during calibration ("10", "13").
PSM = LIVE_PSM


def _find_font():
    """First available font. ImageMagick 7 on Mac (brew) often has NO default
    font -> '-draw text' aborts. Set it explicitly; macOS and Linux/Pi differ."""
    for path in (
        "/System/Library/Fonts/Supplemental/Arial.ttf",    # macOS
        "/System/Library/Fonts/Helvetica.ttc",             # macOS (almost always there)
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",      # Debian / Pi OS
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ):
        if os.path.isfile(path):
            return path
    return None  # none found -> labels dropped, boxes still drawn


FONT = _find_font()


def make_overlay(src, out, boxes, anchor=None):
    cmd = [
        MAGICK, src, "-level", DISPLAY_LEVEL,
        "-fill", "none", "-stroke", "#00ff66", "-strokewidth", "2",
    ]
    for b in boxes:
        rot = b.get("rot", 0)
        if rot:
            # The box matching the CCW-rotated crop is rotated CW around its
            # center in the original. Compute corners explicitly (screen
            # coords, y down):
            cx, cy = b["x"] + b["w"] / 2, b["y"] + b["h"] / 2
            hw, hh = b["w"] / 2, b["h"] / 2
            a = math.radians(rot)
            cos, sin = math.cos(a), math.sin(a)
            pts = []
            for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)):
                px = cx + dx * cos - dy * sin
                py = cy + dx * sin + dy * cos
                pts.append(f"{px:.0f},{py:.0f}")
            cmd += ["-draw", "polygon " + " ".join(pts)]
        else:
            cmd += ["-draw",
                    f"rectangle {b['x']},{b['y']} {b['x'] + b['w']},{b['y'] + b['h']}"]
    if anchor:
        # Anchor point + a short stretch of the band's top edge through it.
        ax, ay, a = anchor["x"], anchor["y"], math.radians(anchor["angle"])
        dx, dy = 150 * math.cos(a), 150 * math.sin(a)
        cmd += ["-stroke", "#ff33ff", "-strokewidth", "3",
                "-draw", f"line {ax - dx:.0f},{ay - dy:.0f} {ax + dx:.0f},{ay + dy:.0f}",
                "-fill", "#ff33ff",
                "-draw", f"circle {ax:.0f},{ay:.0f} {ax + 10:.0f},{ay:.0f}",
                "-fill", "none", "-stroke", "#00ff66", "-strokewidth", "2"]
    if FONT:
        labels = " ".join(f"text {b['x'] + 4},{b['y'] - 8} '{b['name']}'" for b in boxes)
        cmd += ["-stroke", "none", "-fill", "yellow",
                "-font", FONT, "-pointsize", "28", "-draw", labels]
    cmd.append(out)
    subprocess.run(cmd, check=True)


def make_contact(src, out, boxes):
    # Positive, pad-free: answers "is the box on the digit", not "does
    # Tesseract have a quiet zone" (that's make_contact_ocr / process_box).
    tiles = []
    for b in boxes:
        raw = os.path.join(TMP, f"_raw_{b['name']}.png")
        crop_box(src, b, raw)
        tile = os.path.join(TMP, f"_box_{b['name']}.png")
        level = ["-auto-level"] if b["level"] is None else ["-level", b["level"]]
        label = b["name"] + (f"  {b['rot']:+g}" if b.get("rot") else "")
        cmd = [
            MAGICK, raw, "-colorspace", "Gray", *level, "-colorspace", "sRGB",
            "-bordercolor", "#00ff66", "-border", "2",
            "-background", "#222222", "-gravity", "North", "-splice", "0x26",
        ]
        if FONT:
            cmd += ["-fill", "yellow", "-font", FONT,
                    "-pointsize", "20", "-annotate", "+0+3", label]
        cmd.append(tile)
        subprocess.run(cmd, check=True)
        os.remove(raw)
        tiles.append(tile)
    subprocess.run([
        MAGICK, *tiles, "+append",
        "-background", "#222222", "-bordercolor", "#222222", "-border", "6", out,
    ], check=True)
    for t in tiles:
        os.remove(t)


def make_contact_ocr(src, out, boxes):
    """Negated + padded OCR view: the actual process_box TIFF per box (exactly
    what Tesseract receives), labeled with its read 'name: char (conf)'.

    Returns [(name, char, conf), ...] so the caller reuses this single OCR pass
    instead of reading each box twice. Separate file from make_contact so the
    positive placement view stays untouched.
    """
    tiles, reads = [], []
    for b in boxes:
        tif = process_box(src, b, TMP)          # negated, padded, grayscale
        char, conf = ocr_tif(tif, PSM)
        reads.append((b["name"], char, conf))
        label = f"{b['name']}: {char or '?'} ({conf})"
        tile = os.path.join(TMP, f"_ocr_{b['name']}.png")
        cmd = [
            MAGICK, tif, "-colorspace", "sRGB",
            "-bordercolor", "#00ff66", "-border", "2",
            "-background", "#222222", "-gravity", "North", "-splice", "0x30",
        ]
        if FONT:
            cmd += ["-fill", "yellow", "-font", FONT,
                    "-pointsize", "18", "-annotate", "+0+4", label]
        cmd.append(tile)
        subprocess.run(cmd, check=True)
        os.remove(tif)
        tiles.append(tile)
    subprocess.run([
        MAGICK, *tiles, "+append",
        "-background", "#222222", "-bordercolor", "#222222", "-border", "6", out,
    ], check=True)
    for t in tiles:
        os.remove(t)
    return reads


def boxes_for(src, no_anchor):
    """(boxes, anchor) for src as production would read it, or (BOXES, None)
    with no_anchor. Prints which one; exits if the anchor isn't found.
    Shared with boxen_scan.py and measure_levels.py."""
    if no_anchor:
        print("anchor: off (--no-anchor-calculation), BOXES unmoved")
        return BOXES, None
    try:
        boxes, anchor = locate_boxes(src)
    except AnchorError as e:
        print(f"anchor: FAILED - {e}")
        print("        (production would skip this photo; "
              "--no-anchor-calculation reads BOXES unmoved)")
        sys.exit(2)
    print(f"anchor: x={anchor['x']:.1f} y={anchor['y']:.1f} "
          f"angle={anchor['angle']:.2f}° band={anchor['band']:.1f}  "
          f"-> vs REF_ANCHOR: {anchor_shift(anchor)}")
    return boxes, anchor


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 boxen_test.py <foto.jpg> [--ocr] [--no-anchor-calculation]")
        sys.exit(1)

    src = sys.argv[1]
    opts = sys.argv[2:]
    unknown = [a for a in opts if a not in ("--ocr", "--no-anchor-calculation")]
    if unknown:
        print(f"Unknown option(s): {' '.join(unknown)}")
        sys.exit(1)
    do_ocr = "--ocr" in opts
    if not os.path.isfile(src):
        print(f"File not found: {src}")
        sys.exit(1)

    boxes, anchor = boxes_for(src, "--no-anchor-calculation" in opts)

    base = os.path.splitext(os.path.basename(src))[0]
    overlay, contact = f"{base}_overlay.png", f"{base}_boxen.png"

    make_overlay(src, overlay, boxes, anchor)
    make_contact(src, contact, boxes)
    print(f"written: {overlay}  (photo with boxes drawn)")
    print(f"written: {contact}  (boxes side by side, positive)")

    if do_ocr:
        ocr_png = f"{base}_ocr.png"
        reads = make_contact_ocr(src, ocr_png, boxes)
        print(f"written: {ocr_png}  (negated + padded, what Tesseract sees)")
        print(f"\nOCR per box (Tesseract --psm {PSM}):")
        for name, char, conf in reads:
            print(f"  {name}: {char!r:6} conf={conf}")
        print("  result: " + "".join(c if c else "?" for _, c, _ in reads))


# ---------------------------------------------------------------------------
# MEASURING level values per box (once placement is right), one box at a time:
#   convert foto.jpg -crop 140x250+520+452 +repage -colorspace Gray \
#     -format "%[fx:100*minima] %[fx:100*maxima]" info:
# Output e.g. "4.1 36.8" -> level: "4%,37%" in that box.
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    main()
