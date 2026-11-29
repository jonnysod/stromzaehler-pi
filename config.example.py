# Vorlage für config.py
# Kopiere diese Datei zu config.py und trage deine eigenen Werte ein:
#   cp config.example.py config.py
# config.py selbst wird nicht committed (siehe .gitignore).

# ---------------------------------------------------------------------------
# Pfade (Daten-Repo und flüchtige Arbeitsdateien)
# ---------------------------------------------------------------------------

# Absoluter Pfad zum lokalen Klon des Daten-Repos (z.B. stromzaehler-daten)
DATA_REPO_DIR = "/home/jonny/stromzaehler-daten"

# Ring-Puffer: Frame-JSON (gitignored, flüchtig)
RING_BUFFER_PATH = "/home/jonny/stromzaehler-daten/tick_state.json"

# Grenzfoto: von tick(keep_photo=True) hier abgelegt, von consolidate übernommen
KEEP_PHOTO_PATH = "/home/jonny/stromzaehler-daten/boundary.jpg"

# Rohframe-Log: JSONL, eine Zeile pro Frame (gitignored, rotierend ~1 MB)
RAW_FRAMES_LOG_PATH = "/home/jonny/stromzaehler-daten/raw_frames.jsonl"

# ---------------------------------------------------------------------------
# Ring-Puffer & Konsolidierung
# ---------------------------------------------------------------------------

# Maximale Anzahl Frames im Ring-Puffer (Reserve: ~45 min, läuft cron-unabhängig)
RING_BUFFER_SIZE = 45

# Wie viele der jüngsten Frames consolidate() für den Vote heranzieht
CONSOLIDATE_LOOKBACK = 30

# ---------------------------------------------------------------------------
# Debug: Box-Crops (nur während der Kalibrierung aktivieren)
# ---------------------------------------------------------------------------

# Setzt auf True, um pro Frame 7 TIF-Crops zu schreiben (SD-Verschleiß beachten!)
DEBUG_BOX_CROPS = False

# Zielverzeichnis für die TIF-Crops (gitignored); Retention via systemd-tmpfiles
DEBUG_BOX_CROPS_DIR = "/home/jonny/stromzaehler-daten/debug_crops"

# ---------------------------------------------------------------------------
# Reader: womit die Ziffern gelesen werden
# ---------------------------------------------------------------------------

# "jomjol": CNN-Modell von AI-on-the-edge (stufenloser Wert pro Rolle)
# "tesseract": OCR wie bisher (ganze Ziffer pro Box)
READER = "jomjol"

# jomjol-Modelle, relativ zum Repo-Verzeichnis (oder absolut).
# dig-cont liefert den Wert, class11 nur einen Rohwert für Vergleiche
# (None = class11 nicht laufen lassen).
JOMJOL_MODEL = "models/dig-cont_0900_s3_q.tflite"
JOMJOL_CLASS11_MODEL = "models/dig-class11_1910_s2_q.tflite"

# Tor 1 "erkannt", pro Reader, weil die Konfidenzen nicht vergleichbar sind:
#   tesseract: Tesseract-Konfidenz. Bewusst niedrig - korrekte Reads haben bei
#              Unschärfe oft conf ~5, Fehlreads oft 0.
#   jomjol   : round(100 * (p(n) + p(Nachbar))), siehe boxen.jomjol_decode.
# Ein Read zählt für die Treppe nur ab dieser Konfidenz. An echten Daten nachtunen.
GATE_MIN_CONF = {"tesseract": 5, "jomjol": 50}

# ---------------------------------------------------------------------------
# Kipp-Regel (Anker-Revision im Tail-Entrollen, siehe plan-consolidate-ergaenzung.md)
# ---------------------------------------------------------------------------

# Nach so vielen untereinander monotonen Widerspruchs-Frames (seit der letzten
# ausreichend sicheren Bestätigung der Historie) wird der Anker gekippt.
KIPP_AFTER = 3

# Experimentell: Widerspruchs-Frames zählen nur, wenn ihre Konfidenz mindestens
# so hoch ist wie die höchste der Lesungen, die beim Kippen verworfen würden.
# Im Zufallstest schadete das; an echten Daten mit replay.py vergleichen.
KIPP_RELATIVE_CONFIDENCE = False

# Angenommene maximale Hauslast in Watt. Bestimmt das Schritt-Limit pro Frame
# (ceil(MAX_POWER_W * elapsed_min / 60) Wh, 1-Minuten-Floor gegen
# NTP-Rückwärtssprünge) und die Plausibilität zwischen zwei Entries
# (MAX_POWER_W * elapsed_min / 60 Wh). Anheben bei Wallbox/Wärmepumpe.
MAX_POWER_W = 10000

# ---------------------------------------------------------------------------
# Plausibilität & Startwert
# ---------------------------------------------------------------------------

# Manuell abgelesener Startwert als Wh-Integer, falls noch keine (plausible)
# Messung existiert oder die letzte außerhalb von SEARCH_DAYS_FOR_PLAUSIBLE_DATA liegt.
# Beispiel: Ablesung 52983.8 kWh → siebenstellig 0529838 → 52983800 Wh
INITIAL_VALUE = 0
INITIAL_VALUE_TIMESTAMP = "2026-01-01T00:00:00Z"

# Nur noch für den Altpfad capture.py. consolidate.py leitet die Plausibilität
# aus MAX_POWER_W ab.
MAX_PLAUSIBLE_INCREASE_PER_15_MIN = 5000

# Wie viele Tage rückwirkend nach der letzten plausiblen Messung gesucht wird.
SEARCH_DAYS_FOR_PLAUSIBLE_DATA = 7
