#!/usr/bin/env python3
import os
import json
import threading
from datetime import datetime
from flask import Flask, render_template, jsonify, send_from_directory, abort

from settings import DATA_REPO_DIR, INITIAL_VALUE, DASHBOARD_SPANS_H, DASHBOARD_DEFAULT_SPAN_H

DATA_DIR = os.path.join(DATA_REPO_DIR, "data")

FOLDER_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%S"

# The boundary photo consolidate stores in every entry folder.
PHOTO_FILE = "foto.jpg"
# consolidate never changes a stored photo (a revised entry changes only
# value_raw and note), so the browser may keep photos for long.
PHOTO_MAX_AGE_S = 365 * 24 * 60 * 60

# Parsed entry.json per folder name. consolidate rewrites only the newest
# entry: the run that writes entry N corrects entry N-1, and nothing touches
# N-1 after that. So every entry except the newest is final and is read once.
# The newest two are read again on every scan, because a scan can fall
# between consolidate writing N and correcting N-1. A restart of the service
# empties the cache (e.g. after editing the data repo by hand).
VOLATILE_NEWEST_ENTRIES = 2
_entry_cache = {}
# Flask serves requests in threads, and the page fetches its APIs in parallel.
_cache_lock = threading.Lock()

app = Flask(__name__)


def parse_folder_timestamp(value):
    return datetime.strptime(value, FOLDER_TIMESTAMP_FORMAT + "%z")


def _read_entry(entry_name):
    """entry.json of one folder, or None if it is missing or not complete yet
    (consolidate creates the folder first and writes the file after)."""
    entry_file = os.path.join(DATA_DIR, entry_name, "entry.json")
    try:
        with open(entry_file) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _load_entries():
    """All entries in folder order as (name, entry), through the cache."""
    with _cache_lock:
        names = []
        for name in sorted(os.listdir(DATA_DIR)):
            # Only names not cached yet are checked and read: strptime on
            # every folder of a year would cost more than the cache saves.
            if name not in _entry_cache:
                try:
                    parse_folder_timestamp(name)
                except ValueError:
                    continue
                data = _read_entry(name)
                if data is not None:
                    _entry_cache[name] = data
            names.append(name)

        # Read the newest entries again. Folders without a complete
        # entry.json don't count, like in consolidate's search for the
        # previous entry.
        refreshed = 0
        for name in reversed(names):
            if refreshed == VOLATILE_NEWEST_ENTRIES:
                break
            data = _read_entry(name)
            if data is None:
                _entry_cache.pop(name, None)
                continue
            _entry_cache[name] = data
            refreshed += 1

        return [(name, _entry_cache[name]) for name in names if name in _entry_cache]


def scan_data():
    plausible_entries = []
    implausible_timestamps = []

    if not os.path.isdir(DATA_DIR):
        return plausible_entries, implausible_timestamps

    for _, data in _load_entries():
        timestamp = data.get("timestamp")
        value_raw = data.get("value_raw", "")

        if not timestamp:
            continue

        if data.get("plausible") and isinstance(value_raw, int):
            plausible_entries.append({
                "timestamp": timestamp,
                "value": value_raw,   # Wh integer; the page divides by 1000 on the client
            })
        else:
            implausible_timestamps.append(timestamp)

    return plausible_entries, implausible_timestamps


@app.route("/")
def index():
    page_config = {
        "spans_h": DASHBOARD_SPANS_H,
        "default_span_h": DASHBOARD_DEFAULT_SPAN_H,
    }
    return render_template("index.html", page_config=page_config)


@app.route("/photo/<entry_name>")
def photo(entry_name):
    """The photo of one entry; entry_name is its folder name."""
    try:
        parse_folder_timestamp(entry_name)
    except ValueError:
        abort(404)
    return send_from_directory(os.path.join(DATA_DIR, entry_name), PHOTO_FILE,
                               max_age=PHOTO_MAX_AGE_S)


@app.route("/api/data/absolute")
def api_absolute():
    entries, _ = scan_data()
    return jsonify(entries)


@app.route("/api/data/implausible")
def api_implausible():
    _, implausible_timestamps = scan_data()
    return jsonify(implausible_timestamps)


@app.route("/api/data/stats")
def api_stats():
    entries, _ = scan_data()

    if not entries:
        return jsonify({"total_since_start": None})

    latest_value = entries[-1]["value"]

    try:
        start_value = int(INITIAL_VALUE) if INITIAL_VALUE else entries[0]["value"]
    except (TypeError, ValueError):
        start_value = entries[0]["value"]

    return jsonify({"total_since_start": latest_value - start_value})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
