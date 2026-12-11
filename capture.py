#!/usr/bin/env python3
import subprocess
import time
import json
import hashlib
import os
from datetime import datetime, timedelta, timezone
import RPi.GPIO as GPIO
from settings import (
    DATA_REPO_DIR,
    INITIAL_VALUE,
    INITIAL_VALUE_TIMESTAMP,
    MAX_PLAUSIBLE_INCREASE_PER_15_MIN,
    SEARCH_DAYS_FOR_PLAUSIBLE_DATA,
)

LED_PIN = 27
DATA_DIR = os.path.join(DATA_REPO_DIR, "data")

# Folder name: basic format (no separators, safe for file systems)
FOLDER_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%S"
# entry.json: extended format (more readable, valid ISO 8601)
ENTRY_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S"
# Both always in UTC, the "Z" is appended by hand when writing.
# When parsing, strptime with "%z" has accepted the literal "Z" as UTC offset
# since Python 3.7 and returns a timezone-aware datetime.

MAX_ATTEMPTS = 3


def format_folder_timestamp(dt):
    return dt.strftime(FOLDER_TIMESTAMP_FORMAT) + "Z"


def format_entry_timestamp(dt):
    return dt.strftime(ENTRY_TIMESTAMP_FORMAT) + "Z"


def parse_folder_timestamp(value):
    return datetime.strptime(value, FOLDER_TIMESTAMP_FORMAT + "%z")


def parse_entry_timestamp(value):
    return datetime.strptime(value, ENTRY_TIMESTAMP_FORMAT + "%z")


def take_photo(entry_dir):
    image_raw = os.path.join(entry_dir, "foto.jpg")
    image_ocr = os.path.join(entry_dir, "ocr.jpg")

    GPIO.setmode(GPIO.BCM)
    GPIO.setup(LED_PIN, GPIO.OUT)

    try:
        GPIO.output(LED_PIN, True)
        time.sleep(0.5)

        subprocess.run([
            "rpicam-still",
            "--autofocus-mode", "manual",
            "--lens-position", "22",
            "--rotation", "180",
            "--width", "2304",
            "--height", "1296",
            "--quality", "80",
            "-o", image_raw
        ], check=True)

    finally:
        GPIO.output(LED_PIN, False)
        GPIO.cleanup()

    subprocess.run([
        "convert", image_raw,
        "-crop", "1350x290+50+420",
        "-level", "3%,38%",
        "-negate",
        "-colorspace", "Gray",
        image_ocr
    ], check=True)

    result = subprocess.run(
        ["tesseract", image_ocr, "stdout",
         "--psm", "8",
         "-c", "tessedit_char_whitelist=0123456789"],
        capture_output=True, text=True, check=True
    )

    value = result.stdout.strip()
    return image_raw, value


def sha256_of_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def get_previous_entry():
    # Walks from the newest to the oldest folder and skips folders without
    # (or not yet with) entry.json - e.g. its own, just created folder, or
    # leftovers of an aborted run.
    # Important: must be called BEFORE the new entry_dir is created,
    # otherwise it would see itself as the "previous" entry.
    if not os.path.isdir(DATA_DIR):
        return None

    entries = sorted(os.listdir(DATA_DIR), reverse=True)

    for entry_name in entries:
        entry_file = os.path.join(DATA_DIR, entry_name, "entry.json")
        if os.path.isfile(entry_file):
            with open(entry_file) as f:
                return json.load(f)

    return None


def bootstrap_entry():
    if INITIAL_VALUE is None:
        return None
    return {"value_raw": INITIAL_VALUE, "timestamp": INITIAL_VALUE_TIMESTAMP}


def get_last_plausible_entry():
    last_plausible = bootstrap_entry()

    if not os.path.isdir(DATA_DIR):
        return last_plausible

    cutoff = datetime.now(timezone.utc) - timedelta(days=SEARCH_DAYS_FOR_PLAUSIBLE_DATA)
    entries = sorted(os.listdir(DATA_DIR))

    for entry_name in entries:
        try:
            entry_time = parse_folder_timestamp(entry_name)
        except ValueError:
            continue  # folder name does not match the expected format

        if entry_time < cutoff:
            continue  # outside the search window, the file is not even opened

        entry_file = os.path.join(DATA_DIR, entry_name, "entry.json")
        if not os.path.isfile(entry_file):
            continue

        with open(entry_file) as f:
            data = json.load(f)

        value = data.get("value_raw", "")
        timestamp = data.get("timestamp", "")

        if check_plausibility(value, timestamp, last_plausible):
            last_plausible = data

    return last_plausible


def check_plausibility(value, current_timestamp, previous_entry):
    if len(value) != 6 or not value.isdigit():
        return False

    if previous_entry is None:
        return True

    previous_value = previous_entry.get("value_raw", "")
    if len(previous_value) != 6 or not previous_value.isdigit():
        return True  # previous value itself not reliable, no comparison possible

    previous_timestamp = previous_entry.get("timestamp")
    try:
        previous_time = parse_entry_timestamp(previous_timestamp)
        current_time = parse_entry_timestamp(current_timestamp)
    except (TypeError, ValueError):
        return True  # timestamp missing/invalid, no time-based comparison possible

    elapsed_minutes = max((current_time - previous_time).total_seconds() / 60, 1)
    max_allowed_increase = MAX_PLAUSIBLE_INCREASE_PER_15_MIN * (elapsed_minutes / 15)

    diff = int(value) - int(previous_value)
    return 0 <= diff <= max_allowed_increase


def check_plausibility_relaxed(value, current_timestamp, last_plausible_entry):
    """Fallback check after a repeated plausible=false with the same value.

    Checks whether the value without its last digit (precision of 10) would be
    plausible against the last plausible value without its last digit. Catches
    the roll counter failure where a misread of a last digit in transition
    blocks a correct following value
    (e.g. misread "052993" anchors itself, correct "052992" are rejected).

    Only called when:
    - the previous entry has plausible=false
    - the previous value is identical to the current value
    - the normal check has already failed
    """
    if not last_plausible_entry:
        return False

    truncated_value = value[:-1]
    truncated_prev = {
        "value_raw": last_plausible_entry["value_raw"][:-1],
        "timestamp": last_plausible_entry["timestamp"],
    }

    # check_plausibility expects 6-digit values - here we deliberately pass
    # 5-digit ones, so its length check would fail. Hence the core logic is
    # repeated here without the length check.
    if not truncated_value.isdigit() or not truncated_prev["value_raw"].isdigit():
        return False

    previous_timestamp = truncated_prev["timestamp"]
    try:
        previous_time = parse_entry_timestamp(previous_timestamp)
        current_time = parse_entry_timestamp(current_timestamp)
    except (TypeError, ValueError):
        return False

    elapsed_minutes = max((current_time - previous_time).total_seconds() / 60, 1)
    max_allowed_increase = MAX_PLAUSIBLE_INCREASE_PER_15_MIN * (elapsed_minutes / 15)

    diff = int(truncated_value) - int(truncated_prev["value_raw"])
    return 0 <= diff <= max_allowed_increase


def write_entry(timestamp, entry_dir, image_raw, value, plausible, previous_entry, note=None):
    image_hash = sha256_of_file(image_raw)
    prev_hash = previous_entry["entry_hash"] if previous_entry else None

    entry = {
        "timestamp": timestamp,
        "value_raw": value,
        "plausible": plausible,
        "image_hash": image_hash,
        "prev_hash": prev_hash,
    }

    if note is not None:
        entry["note"] = note

    entry_string = json.dumps(entry, sort_keys=True)
    entry_hash = hashlib.sha256(entry_string.encode()).hexdigest()
    entry["entry_hash"] = entry_hash

    entry_file = os.path.join(entry_dir, "entry.json")
    with open(entry_file, "w") as f:
        json.dump(entry, f, indent=2)

    return entry_file


def git_commit_and_push(timestamp, entry_dir):
    subprocess.run(["git", "add", entry_dir], cwd=DATA_REPO_DIR, check=True)
    subprocess.run(
        ["git", "commit", "-m", f"Measurement {timestamp}"],
        cwd=DATA_REPO_DIR, check=True
    )
    subprocess.run(["git", "push"], cwd=DATA_REPO_DIR, check=True)


if __name__ == "__main__":
    now = datetime.now(timezone.utc)
    folder_timestamp = format_folder_timestamp(now)
    entry_timestamp = format_entry_timestamp(now)

    # Order matters: find previous_entry BEFORE entry_dir is created
    # (see the comment in get_previous_entry()).
    previous_entry = get_previous_entry()          # for the hash chain (no gaps)
    last_plausible_entry = get_last_plausible_entry()  # for the value comparison

    entry_dir = os.path.join(DATA_DIR, folder_timestamp)
    os.makedirs(entry_dir, exist_ok=True)

    note = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        image_raw, value = take_photo(entry_dir)
        plausible = check_plausibility(value, entry_timestamp, last_plausible_entry)
        print(f"Attempt {attempt}: value={value} plausible={plausible}")

        if plausible:
            break

    if not plausible:
        prev_not_plausible = previous_entry and not previous_entry.get("plausible")
        prev_same_value = previous_entry and previous_entry.get("value_raw") == value
        if prev_not_plausible and prev_same_value:
            if check_plausibility_relaxed(value, entry_timestamp, last_plausible_entry):
                plausible = True
                note = "relaxed_truncation"
                print(f"Relaxed check applies: {value} accepted (note: relaxed_truncation)")

    entry_file = write_entry(entry_timestamp, entry_dir, image_raw, value, plausible, previous_entry, note)
    git_commit_and_push(entry_timestamp, entry_dir)

    print(f"Meter reading: {value} (plausible: {plausible}{f', note: {note}' if note else ''})")
    print(f"Committed and pushed: {entry_timestamp}")
