#!/usr/bin/env python3
"""
Viertelstunden-Konsolidierung: aus dem Ring-Puffer einen autorisierten
Wh-Integer + Foto + entry.json + commit/push erzeugen.

Implementiert den korrigierten Algorithmus aus plan-consolidate-ergaenzung.md
(ersetzt die ursprüngliche D2/D5-Klassifikation und Hash-Chain vollständig):

  - Carry bestimmt die Block/Tail-Grenze, nicht eine Mehrheits-Klassifikation
    vorab (Abschnitt 1). Der Tail startet immer zweistellig [d6, Z], weil ein
    Z-Überlauf nur gemeinsam mit d6 beurteilbar ist - als gemeinsame Zahl
    behandelt, erzwingt das automatisch den "joint mit d6"-Check.
  - Kipp-Regel / Treppe (Abschnitt 2): legale Nachfolger hängen sich sofort
    ein; Widersprüche brauchen drei monotone Bestätiger, um den Anker
    rückwirkend zu kippen - notfalls bis vor die Saat (Fix A). Eine
    Bestätigung der Historie setzt laufende Widersprüche nur zurück, wenn sie
    mindestens so sicher gelesen ist wie der sicherste davon. Schützt gegen
    den +1-Ratchet-Fehler und gegen eine falsche Saat.
  - Schritt-Limit pro Frame aus MAX_POWER_W, nicht aus dem 15-Minuten-Limit
    (Abschnitt 3).
  - Leeres Z am Grenzframe: einstufige Rekonstruktion über gevotetes D6
    gegen den letzten "both-good"-Anker (Abschnitt 5).
  - Hash-Modell B1 (Abschnitt 6): kein entry_hash/prev_hash mehr, Git trägt
    die Integrität. Nur image_hash bleibt als unveränderlicher Anker.
  - Jüngster Eintrag ist überschreibbar (Abschnitt 7): der Ring-Puffer
    spannt über zwei Fenster, sodass ein Grenz-Spike im nächsten Lauf durch
    inzwischen vorliegende Folgeframes korrigiert werden kann.

Alles rechnet durchgehend in Wh und ist unabhängig vom Reader: jede Box
liefert {"value": float | None, "conf": int}. Der Tail ist eine Wh-Zahl inkl.
Z (Z × 100, auf 10 Wh gerundet), Periode 1000 × 10^(d-Stellen im Tail). Die
ganze Ziffer einer d-Stelle: den Überhang von Z über die 9 abziehen, solange
ein Übertrag läuft, dann runden (_frame_digits). Für Tesseract (ganze
Zahlen) ist das reines Runden.

Aufruf via cron:
  0,15,30,45 * * * *  /usr/bin/python3 /home/jonny/stromzaehler-pi/consolidate.py
"""
import hashlib
import json
import logging
import math
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

# tick (Kamera/GPIO) wird erst in consolidate() bzw. __main__ importiert, damit
# der reine Kern compute_value() auch ohne Pi-Hardware importierbar ist
# (Replay auf dem Mac).
from config import (
    DATA_REPO_DIR,
    RING_BUFFER_PATH,
    CONSOLIDATE_LOOKBACK,
    GATE_MIN_CONF,
    KIPP_AFTER,
    KIPP_RELATIVE_CONFIDENCE,
    MAX_POWER_W,
    KEEP_PHOTO_PATH,
    INITIAL_VALUE,
    INITIAL_VALUE_TIMESTAMP,
    READER,
    SEARCH_DAYS_FOR_PLAUSIBLE_DATA,
)

# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------
_TS_FMT = "%Y-%m-%dT%H:%M:%S"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)sZ %(levelname)s %(message)s",
    datefmt=_TS_FMT,
)
log = logging.getLogger(__name__)

DATA_DIR = os.path.join(DATA_REPO_DIR, "data")

# Timestamp-Formate (konsistent mit tick.py)
_FOLDER_FMT   = "%Y%m%dT%H%M%S"        # Ordnername
_ENTRY_FMT    = "%Y-%m-%dT%H:%M:%S"    # entry.json "timestamp"
_FRAME_T_FMT  = "%Y-%m-%dT%H:%M:%S"    # Frame "t" (wie tick.py schreibt)

# Stellen-Reihenfolge, wie sie in den Frames vorliegt (links -> rechts)
BOX_NAMES = ["d1", "d2", "d3", "d4", "d5", "d6", "Z"]

# Reihenfolge, in der der Tail nach links erweitert wird, falls der Carry
# über eine zweistellige [d6,Z]-Trajektorie hinausläuft (Kaskaden-Fall).
TAIL_WIDEN_ORDER = ["d5", "d4", "d3", "d2", "d1"]

# Stellenwert der d-Stellen in Wh (d6 = ganze kWh). Z hat keinen festen
# Stellenwert, sondern geht als Wh-Zahl ein (_z_wh).
PLACE_WH = {"d1": 10 ** 8, "d2": 10 ** 7, "d3": 10 ** 6,
            "d4": 10 ** 5, "d5": 10 ** 4, "d6": 10 ** 3}


# ---------------------------------------------------------------------------
# Lesungen -> Ziffern / Wh
# ---------------------------------------------------------------------------

def _read(frame: dict, name: str) -> tuple:
    """(value, conf) einer Box im Frame; (None, 0) wenn sie fehlt."""
    r = frame["reads"].get(name) or {}
    return r.get("value"), r.get("conf", 0)


def _round_half_up(x: float) -> int:
    """Kaufmännisch runden (Pythons round() rundet 6.5 auf 6)."""
    return math.floor(x + 0.5)


def _z_wh(value: float) -> int:
    """Z-Wert -> Wh, auf 10 Wh gerundet, Bereich 0 ... 1000.
    Kein mod: Z = 9,97 ergibt 1000 Wh. Zusammen mit d6 aus _frame_digits
    (d6 = 6,97 -> round(6,97 - 0,97) = 6) ergibt das den richtigen Tail-Wert
    6000 + 1000 = 7000."""
    return _round_half_up(value * 10) * 10


def _tail_period(tail_names: list) -> int:
    """Periode des Tails in Wh: 1000 × 10^(Anzahl d-Stellen), also
    10 000 Wh für [d6, Z]."""
    return 10 ** (len(tail_names) + 2)


def _frame_digits(frame: dict) -> dict:
    """
    Ganze Ziffern d1..d6 eines Frames.

    Mechanik des Rollenzählwerks: Eine Rolle dreht nur, während die Rolle
    rechts daneben von ihrer 9 auf die 0 dreht, und dann im Gleichschritt
    mit ihr. Ein Übertrag läuft deshalb immer von Z aus: d6 dreht, während
    Z von 9 auf 0 geht; d5 nur, wenn zusätzlich d6 auf der 9 steht, usw.
    Alle Rollen, die gerade mitdrehen, stehen um denselben Betrag über ihrer
    ganzen Ziffer: um den Überhang von Z über die 9.

    Regel:
      überhang = Z - 9, wenn Z > 9, sonst 0
      für d6, d5, ..., d1:
          ziffer = round(wert - überhang) mod 10
          ist die Ziffer nicht 9, endet der Übertrag: überhang = 0
          für alle Stellen weiter links (sie stehen)

    Den Überhang abziehen und dann runden verträgt ±0,5 Lesefehler pro Rolle.

    Beispiele:
      Z = 9,05, d6 = 9,98 (steht eigentlich bei 0,05), d5 = 8,0039:
        d6 = round(9,98 - 0,05) = 10 -> 0. Nicht 9, also endet der Übertrag:
        d5 = round(8,0039) = 8. Abrunden statt Überhang abziehen ergäbe d6 = 9.
      Kaskade 0536699 -> 0536700, Z = 9,77, d6 = 9,86, d5 = 6,64:
        d6 = round(9,86 - 0,77) = 9, Übertrag läuft weiter;
        d5 = round(6,64 - 0,77) = 6, endet; d4 und weiter links werden gerundet.

    Die 9 ist die Ziffer, von der aus eine Rolle die nächste mitnimmt, kein
    Schwellwert. An serie-20261115 gemessen (Median von d6 über seiner ganzen
    Ziffer, je nach Z): d6 bleibt bis Z ≈ 9,1 stehen, holt bis Z ≈ 9,4 auf
    und läuft dann im Gleichschritt mit Z. Die Abweichung (≤ 0,1) liegt weit
    innerhalb der ±0,5, die das Runden verträgt.

    Nicht erkannte Stelle (value None): Ziffer None, und links davon wird
    ohne Überhang gerundet (angenommen: der Übertrag endet hier). Für den
    Tail ist das folgenlos, Tor 1 verwirft solche Frames ohnehin.
    Tesseract liefert ganze Zahlen und Z <= 9: der Überhang ist immer 0,
    die Regel ist dann reines Runden.

    Rückgabe: {name: (ziffer | None, conf)} für d1..d6.
    """
    digits = {}
    z, _ = _read(frame, "Z")
    overhang = z - 9 if z is not None and z > 9 else 0.0
    for name in reversed(BOX_NAMES[:-1]):           # d6, d5, ..., d1
        value, conf = _read(frame, name)
        if value is None:
            digits[name] = (None, conf)
            overhang = 0.0
            continue
        digit = _round_half_up(value - overhang) % 10
        digits[name] = (digit, conf)
        if digit != 9:
            overhang = 0.0                          # Übertrag endet hier
    return digits


def _frame_digit(frame: dict, name: str) -> tuple:
    """(ganze Ziffer, conf) einer d-Stelle in diesem Frame; (None, conf),
    wenn die Box nicht erkannt ist. Siehe _frame_digits."""
    return _frame_digits(frame)[name]


# ---------------------------------------------------------------------------
# Timestamp-Helfer
# ---------------------------------------------------------------------------

def _fmt_folder(dt: datetime) -> str:
    return dt.strftime(_FOLDER_FMT) + "Z"


def _fmt_entry(dt: datetime) -> str:
    return dt.strftime(_ENTRY_FMT) + "Z"


def _parse_entry(s: str) -> datetime:
    return datetime.strptime(s, _ENTRY_FMT + "%z")


def _parse_frame_t(s: str) -> datetime:
    return datetime.strptime(s, _FRAME_T_FMT + "%z")


def _floor_to_quarter(dt: datetime) -> datetime:
    return dt.replace(minute=(dt.minute // 15) * 15, second=0, microsecond=0)


# ---------------------------------------------------------------------------
# Puffer lesen
# ---------------------------------------------------------------------------

def _load_frames() -> list:
    """Lädt den vollständigen Ring-Puffer (bis RING_BUFFER_SIZE Frames,
    spannt über ~2 Fenster - wichtig für die Überschreib-Logik in Abschnitt 7)."""
    if not os.path.isfile(RING_BUFFER_PATH):
        return []
    with open(RING_BUFFER_PATH, encoding="utf-8") as f:
        return json.load(f).get("frames", [])


# ---------------------------------------------------------------------------
# Konfidenzgewichtete Mehrheit (für Block-Stellen)
# ---------------------------------------------------------------------------

def _weighted_vote(readings: list) -> tuple:
    """
    readings: Liste von (ziffer, konfidenz). None-Ziffern werden ignoriert.
    Gibt (gewinner_ziffer, gesamtgewicht) zurück, (None, 0) falls nichts Gültiges da ist.
    """
    weights = {}
    for digit, conf in readings:
        if digit is not None:
            weights[digit] = weights.get(digit, 0) + max(conf, 1)
    if not weights:
        return None, 0
    winner = max(weights, key=lambda d: weights[d])
    return winner, weights[winner]


def _vote_block(frames: list, block_names: list) -> dict:
    """Für jede Block-Stelle konfidenzgewichtete Mehrheit über alle Frames,
    über die ganzen Ziffern aus _frame_digits."""
    result = {}
    for name in block_names:
        readings = [_frame_digit(frame, name) for frame in frames]
        winner, _ = _weighted_vote(readings)
        result[name] = winner
    return result


# ---------------------------------------------------------------------------
# Schritt-Limit (Abschnitt 3): Magnitude-Bound aus MAX_POWER_W, nicht Ordnung
# ---------------------------------------------------------------------------

def _step_limit_wh(elapsed_min: float, max_power_w: int) -> int:
    """
    Größter erlaubter Schritt in Wh: ceil(MAX_POWER_W * elapsed_min / 60),
    mit 1-Minuten-Floor (10000 W -> 167 Wh pro Minute).
    Der Floor ist der Guard gegen Δt<=0 bei NTP-Rückwärtssprüngen - die
    Reihenfolge bleibt davon unberührt, nur wie weit ein Schritt springen darf.
    """
    elapsed_min = max(elapsed_min, 1)
    return max(1, math.ceil(max_power_w * elapsed_min / 60))


# Rückschritte unter einer halben Z-Ziffer (100 Wh) sind Lese-Rauschen des
# stufenlosen Z-Werts (an serie-20261115 gemessen: bis 40 Wh, in rund 8 % der
# Schritte). Echte Fehllesungen sind mindestens eine Z-Ziffer und bleiben
# Widersprüche für die Kipp-Regel. Tesseract liefert nur ganze Z-Ziffern, für
# Tesseract wirkt die Toleranz also nie.
NOISE_BACK_WH = 50


def _legal_step(prev_val: int, val: int, elapsed_min: float, period: int,
                max_power_w: int):
    """
    Ist val ein legaler Nachfolger von prev_val (beide Tail-Wh mod period)?
    Einzige Stelle, die das entscheidet: Treppe, Kandidaten-Treppe und
    Rücksetzpunkt der Kipp-Regel nutzen dieselbe Regel.

    Rückgabe (schritt_wh, anker_wert) oder None (Widerspruch):
      rückwärts um weniger als NOISE_BACK_WH -> (0, prev_val): Rauschen,
          bestätigt den Anker, der Anker bleibt auf seinem Wert (sonst folgte
          die Treppe dem Rauschen nach unten)
      vorwärts bis zum Schritt-Limit, mod-Wrap eingeschlossen -> (diff, val)
    Der Rückschritt wird zuerst geprüft: nach sehr langer Pause (Limit fast
    eine ganze Periode) ist ein kleiner Rückschritt plausibler als ein
    Vorwärtsschritt um fast die ganze Periode.
    """
    diff = (val - prev_val) % period
    if 0 < period - diff < NOISE_BACK_WH:
        return 0, prev_val
    if diff <= _step_limit_wh(elapsed_min, max_power_w):
        return diff, val
    return None


# ---------------------------------------------------------------------------
# Tail-Wert pro Frame
# ---------------------------------------------------------------------------

def _frame_tail_value(frame: dict, tail_names: list):
    """
    Tail eines Frames als Wh-Zahl mod Periode, z.B. [d6, Z]:
    d6 × 1000 + Z_Wh, bei Kaskade kommt d5 × 10 000 dazu usw.
    Gibt (wh, min_konfidenz) zurück, oder (None, None) wenn irgendeine
    Tail-Stelle in diesem Frame nicht erkannt ist (Tor 1, Teil "value").
    """
    wh, confs = 0, []
    for name in tail_names:
        if name == "Z":
            value, conf = _read(frame, "Z")
            if value is None:
                return None, None
            wh += _z_wh(value)
        else:
            digit, conf = _frame_digit(frame, name)
            if digit is None:
                return None, None
            wh += digit * PLACE_WH[name]
        confs.append(conf)
    return wh % _tail_period(tail_names), min(confs)


# ---------------------------------------------------------------------------
# Kipp-Regel: revidierbare Treppe über die Tail-Trajektorie (Abschnitt 2)
# ---------------------------------------------------------------------------

def _candidates_form_staircase(candidates: list, period: int, max_power_w: int) -> bool:
    """Prüft ob die gesammelten Widerspruchs-Kandidaten untereinander selbst
    eine konsistente, monotone Mini-Treppe bilden (sonst: Rauschen, kippt nichts)."""
    prev_val, prev_t = None, None
    for _idx, val, _conf, t in candidates:
        if prev_val is not None:
            elapsed_min = (t - prev_t).total_seconds() / 60
            step = _legal_step(prev_val, val, elapsed_min, period, max_power_w)
            if step is None:
                return False
            val = step[1]
        prev_val, prev_t = val, t
    return True


def _find_rollback_base(history: list, first_candidate: tuple, period: int,
                         max_power_w: int):
    """
    Sucht rückwärts in der Mount-Historie den jüngsten Punkt, von dem aus der
    erste Kandidat ein legaler Vorwärtsschritt wäre. Das ist der Punkt, auf
    den der Anker zurückgesetzt wird - alles danach (der Spike) war der Irrtum
    und wird verworfen, statt fälschlich als riesiger Vorwärts-Wrap vom Spike
    aus weitergerechnet zu werden.

    None = kein Punkt passt, schon die Saat war falsch (-> Fix A im Aufrufer:
    ganze Historie verwerfen).
    """
    _cidx, cval, _cconf, ct = first_candidate
    for pos in range(len(history) - 1, -1, -1):
        _idx, val, _abs, t, _conf = history[pos]
        elapsed_min = (ct - t).total_seconds() / 60
        if elapsed_min <= 0:
            continue
        if _legal_step(val, cval, elapsed_min, period, max_power_w) is not None:
            return pos
    return None


def _try_kipp(history: list, candidates: list, kipp_after: int,
              period: int, max_power_w: int, relative_confidence: bool = False):
    """
    Prüft, ob die gesammelten Widersprüche die Historie kippen dürfen.

    Regel: die letzten kipp_after Kandidaten müssen untereinander eine
    Treppe bilden. Rücksetzpunkt = jüngster Punkt der Historie, an den sie
    legal anschließen; gibt es keinen, war schon die Saat falsch und die
    ganze Historie wird verworfen (Fix A).

    Mit relative_confidence (experimentell) zählen nur "starke" Kandidaten:
    conf >= höchste Konfidenz der Historie, die beim Kippen verworfen würde
    ("ein Gegenbeweis muss mindestens so sicher sein wie das, was er
    verwirft"). Schwächere Kandidaten dazwischen werden übersprungen, brechen
    die Folge aber nicht ab. Die Hürde hängt vom Rücksetzpunkt ab und der vom
    ersten gewählten Kandidaten - daher iterativ: Hürde bestimmen, schwächere
    Kandidaten aussortieren, erneut prüfen. Die Auswahl schrumpft dabei nur,
    die Schleife endet also. Ohne relative_confidence ist die Hürde 0.

    Rückgabe: (neue_historie, fix_a) nach dem Kippen, oder None (nicht
    gekippt). fix_a = True, wenn die ganze Historie verworfen wurde.
    """
    strong = list(candidates)
    while len(strong) >= kipp_after:
        recent = strong[-kipp_after:]
        if not _candidates_form_staircase(recent, period, max_power_w):
            return None

        base_pos = _find_rollback_base(history, recent[0], period, max_power_w)
        kept = history[:base_pos + 1] if base_pos is not None else []
        discarded = history[len(kept):]
        required_conf = max((h[4] for h in discarded), default=0) if relative_confidence else 0

        if all(conf >= required_conf for _i, _v, conf, _t in recent):
            # Kippen. Fix A: passt kein Punkt der Historie (base_pos None),
            # wird die ganze Historie verworfen und der erste Kandidat zur
            # neuen Saat.
            new_history = list(kept)
            for cidx, cval, cconf, ct in recent:
                if not new_history:
                    new_history.append((cidx, cval, cval, ct, cconf))
                    continue
                _li, lv, la, lt, _lc = new_history[-1]
                # legal by construction: base -> first candidate checked by
                # _find_rollback_base, candidates among themselves by
                # _candidates_form_staircase
                step, anchor = _legal_step(lv, cval, (ct - lt).total_seconds() / 60,
                                           period, max_power_w)
                new_history.append((cidx, anchor, la + step, ct, cconf))
            return new_history, base_pos is None

        narrowed = [c for c in strong if c[2] >= required_conf]
        if len(narrowed) == len(strong):
            return None
        strong = narrowed
    return None


def _unroll_tail_staircase(frames: list, tail_names: list,
                            gate_min_conf: int, kipp_after: int,
                            max_power_w: int, relative_confidence: bool = False,
                            trace: list = None) -> list:
    """
    Baut die Treppe über die Tail-Trajektorie in Wh (mod _tail_period).

    Frames werden in Append-Reihenfolge durchlaufen (Index 0 -> Ende = physische
    Aufnahmereihenfolge, nicht nach 't' sortiert - siehe Ergänzung Abschnitt 4).

    Pro Frame, zwei Tore:
      Tor 1 "erkannt": alle Tail-Stellen haben einen value, und die kleinste
        conf >= gate_min_conf. Sonst -> Frame übersprungen (zählt nirgends mit).
      Tor 2 "eingehängt":
        Fall A (legaler Nachfolger nach _legal_step: Schritt <= Limit,
          mod-Wrap inklusive, oder Rückschritt < NOISE_BACK_WH als Rauschen)
          -> sofort eingehängt. Die Kandidatenliste wird nur geleert, wenn
          diese Bestätigung mindestens so sicher gelesen ist wie der
          sicherste gesammelte Widerspruch - sonst würde eine einzige
          schwache Fehllesung, die zufällig zu einer falschen Historie passt,
          eine laufende Korrektur zurücksetzen.
        Fall B (Widerspruch) -> als Kandidat gesammelt. Gekippt wird, wenn
          die letzten kipp_after Kandidaten eine monotone Mini-Treppe
          bilden (s. _try_kipp; optional nur "starke" Kandidaten, siehe
          KIPP_RELATIVE_CONFIDENCE). Die Mount-Historie wird dann auf den letzten
          passenden Punkt ZURÜCKGESETZT (der Spike fällt komplett raus, statt
          als Vorwärts-Wrap mitgerechnet zu werden), und die Kandidaten werden
          ab dort neu eingehängt. Passt kein Punkt, war schon die Saat falsch:
          die Historie wird ganz verworfen (Fix A).

    Der Anker für den jeweils nächsten Vergleich ist immer der letzte
    EINGEHÄNGTE Wert (= Ende der Mount-Historie), nie der letzte bloß erkannte.
    Die Saat (erster solider Read) wird ungeprüft gesetzt - Fix A sorgt
    dafür, dass auch sie gekippt werden kann.

    Rückgabe: mounted = [(frame_idx, absoluter_wert), ...], aufsteigend nach idx.
    absoluter_wert ist NICHT auf 'period' begrenzt - Werte >= period zeigen an,
    dass der Carry über diese Tail-Breite hinausläuft (s. _determine_tail).

    trace (optional, nur Diagnose): wird pro Frame um einen Eintrag ergänzt,
      {"idx", "step"} mit step "skip" (Tor 1 nicht passiert), "seed", "A", "B";
      beim Kippen zusätzlich {"idx", "step": "kipp", "discarded": [idx, ...],
      "mounted": [idx, ...], "fix_a": bool} - verworfene bzw. durch das
      Kippen neu eingehängte Frames. Ändert nichts am Ergebnis.
    """
    def note(**entry):
        if trace is not None:
            trace.append(entry)

    period = _tail_period(tail_names)
    history = []  # [(frame_idx, value_mod_period, absoluter_wert, t, conf), ...]
    candidates = []  # [(frame_idx, value_mod_period, conf, t), ...]

    for idx, frame in enumerate(frames):
        value, conf = _frame_tail_value(frame, tail_names)
        if value is None or conf < gate_min_conf:
            note(idx=idx, step="skip")
            continue  # Tor 1 nicht passiert

        t = _parse_frame_t(frame["t"])

        if not history:
            # Erster solider Read = Saat, wird gesetzt, nicht geprüft.
            history.append((idx, value, value, t, conf))
            candidates = []
            note(idx=idx, step="seed")
            continue

        _a_idx, a_val, a_abs, a_t, _a_conf = history[-1]
        elapsed_min = (t - a_t).total_seconds() / 60
        step = _legal_step(a_val, value, elapsed_min, period, max_power_w)

        if step is not None:
            # Fall A: legaler Nachfolger (auch bei Wrap, z.B. Z 980 -> 20 Wh
            # mit d6 + 1 ergibt diff = 40, weil d6 Teil der gemeinsamen Zahl
            # ist - "joint mit d6" automatisch erzwungen; ohne d6-Tick wäre
            # diff riesig und würde unten landen). Ein kleiner Rückschritt
            # (Rauschen) bestätigt den Anker: Schritt 0, Anker bleibt.
            diff, anchor = step
            history.append((idx, anchor, a_abs + diff, t, conf))
            note(idx=idx, step="A")
            if candidates and conf >= max(c[2] for c in candidates):
                candidates = []
        else:
            # Fall B: Widerspruch -> Kandidat sammeln, Historie bleibt vorerst stehen.
            candidates.append((idx, value, conf, t))
            note(idx=idx, step="B")
            kipped = _try_kipp(history, candidates, kipp_after, period,
                               max_power_w, relative_confidence)
            if kipped is not None:
                new_history, fix_a = kipped
                old_idx = {h[0] for h in history}
                kept = {h[0] for h in new_history}
                note(idx=idx, step="kipp", fix_a=fix_a,
                     discarded=[h[0] for h in history if h[0] not in kept],
                     mounted=[h[0] for h in new_history if h[0] not in old_idx])
                history = new_history
                candidates = []

    return [(idx, abs_val) for idx, _val, abs_val, _t, _conf in history]


def _determine_tail(frames: list, gate_min_conf: int, kipp_after: int,
                     max_power_w: int, relative_confidence: bool = False):
    """
    Findet die minimale Tail-Breite, die den beobachteten Carry vollständig
    trägt (Abschnitt 1). Startet immer zweistellig [d6, Z] - Z lässt sich nie
    allein validieren, ein Überlauf braucht d6 als Mitleser. Erweitert
    iterativ nach links (d5, d4, ...), solange der Carry über die aktuelle
    Breite hinausläuft.

    Rückgabe: (tail_names, mounted, period, trace) für die final passende
    Breite. trace siehe _unroll_tail_staircase (nur Diagnose).
    """
    tail_names = ["d6", "Z"]
    widen_pool = list(TAIL_WIDEN_ORDER)

    while True:
        period = _tail_period(tail_names)
        trace = []
        mounted = _unroll_tail_staircase(
            frames, tail_names, gate_min_conf, kipp_after, max_power_w,
            relative_confidence, trace,
        )
        if not mounted:
            return tail_names, mounted, period, trace  # kein solider Read überhaupt

        carry = mounted[-1][1] // period
        if carry == 0 or not widen_pool:
            return tail_names, mounted, period, trace

        log.info(
            "Carry läuft über Tail %s hinaus (carry=%d) – erweitere nach links.",
            tail_names, carry,
        )
        tail_names = [widen_pool.pop(0)] + tail_names


# ---------------------------------------------------------------------------
# Leeres Z am Grenzframe: einstufige Rekonstruktion (Abschnitt 5)
# ---------------------------------------------------------------------------

def _local_digit_vote(frames: list, name: str, end_idx: int, lookback: int,
                       gate_min_conf: int) -> tuple:
    """Konfidenzgewichtete Mehrheit der ganzen Ziffer von 'name' über die
    letzten `lookback` Frames bis end_idx (inklusive). Für 'D6_grenz' wird
    lookback=1 verwendet (nur der Grenzframe selbst zählt, gegated durch
    Konfidenz) - ein größeres Fenster würde mit älteren Frames verwässern,
    falls d6 genau am Grenzframe tickt (alter Wert gewinnt fälschlich die
    Mehrheit) oder fälschlich auffüllen, wenn der Grenzframe selbst leer ist."""
    start = max(0, end_idx - lookback + 1)
    readings = []
    for frame in frames[start:end_idx + 1]:
        digit, conf = _frame_digit(frame, name)
        if conf >= gate_min_conf:
            readings.append((digit, conf))
    return _weighted_vote(readings)


def _reconstruct_grenz(frames: list, tail_names: list, mounted: list,
                        gate_min_conf: int):
    """
    Einstufige Rekonstruktion: Grenzframe hat kein solides Z, aber evtl. ein
    solides D6. Anker = letztes Frame, in dem D6 UND Z solide im selben Bild
    gelesen wurden (= letzter mounted-Punkt, da Mounten genau das voraussetzt).

    D6_grenz == D6_letzter_Anker     -> Z_Wh = Z_Wh_letzter_Anker  (untere Schranke)
    D6_grenz == D6_letzter_Anker + 1 -> Z_Wh = 0                   (Überlauf gerade passiert)
    sonst                            -> nicht rekonstruierbar

    D6_grenz ist die ganze Ziffer aus _frame_digits; da Z am Grenzframe
    fehlt, wird dabei ohne Überhang gerundet.

    Nur für den Standardfall implementiert, in dem der Tail genau [..., d6, Z]
    ist (immer der Fall, solange kein Kaskaden-Carry weiter nach links lief).
    Bei einer Kaskade wird hier bewusst NICHT tiefer geraten - lieber eine
    ehrliche Lücke als eine zweite, gestapelte Annahme (s. Abschnitt 5: die
    Tiefe der Rekonstruktion ist auf eine Stufe begrenzt, anders als die
    arithmetische Carry-Propagation in _determine_tail).

    Rückgabe: (tail_wh, note) oder (None, None).
    """
    if not mounted or len(tail_names) < 2 or tail_names[-2:] != ["d6", "Z"]:
        return None, None

    grenz_idx = len(frames) - 1
    _last_idx, last_abs = mounted[-1]
    tail_l = last_abs % _tail_period(tail_names)

    d6_l = (tail_l // PLACE_WH["d6"]) % 10
    z_l = tail_l % PLACE_WH["d6"]

    d6_grenz, _conf = _local_digit_vote(
        frames, "d6", grenz_idx, lookback=1, gate_min_conf=gate_min_conf,
    )
    if d6_grenz is None:
        return None, None

    if d6_grenz == d6_l:
        z_reconstructed = z_l
    elif d6_grenz == (d6_l + 1) % 10:
        z_reconstructed = 0
    else:
        return None, None  # weder stabil noch genau +1 -> nicht rekonstruierbar

    # Stellen oberhalb von d6 (falls Tail breiter als 2) unverändert vom
    # letzten Anker übernehmen - sie waren dort laut Carry=0 nachweislich stabil.
    upper_part = tail_l - tail_l % PLACE_WH["d5"]
    tail_wh = upper_part + d6_grenz * PLACE_WH["d6"] + z_reconstructed
    return tail_wh, "z_reconstructed_from_d6"


def _resolve_grenz_tail(frames: list, tail_names: list, mounted: list,
                         gate_min_conf: int):
    """
    Tail-Wert in Wh für den Grenzframe (= frames[-1]).
    Bevorzugt: Grenzframe wurde selbst in der Treppe eingehängt -> direkt verwenden.
    Fallback: einstufige D6-Rekonstruktion.
    Sonst: (None, None) -> kein Entry.
    """
    if not mounted:
        return None, None

    grenz_idx = len(frames) - 1
    last_idx, last_abs = mounted[-1]

    if last_idx == grenz_idx:
        return last_abs % _tail_period(tail_names), None

    return _reconstruct_grenz(frames, tail_names, mounted, gate_min_conf)


# ---------------------------------------------------------------------------
# Wert zusammensetzen
# ---------------------------------------------------------------------------

def _compose_wh(block: dict, block_names: list, tail_wh):
    """Block-Ziffern × Stellenwert (d1 = 10⁸ … d5 = 10⁴ Wh) + Tail in Wh.
    None, wenn eine Block-Stelle keinen Gewinner hat oder der Tail fehlt."""
    if tail_wh is None:
        return None
    wh = tail_wh
    for name in block_names:
        digit = block.get(name)
        if digit is None:
            return None
        wh += digit * PLACE_WH[name]
    return wh


# ---------------------------------------------------------------------------
# Plausibilität (unverändert in der Logik, nur in Wh)
# ---------------------------------------------------------------------------

def _get_previous_entry():
    """Jüngsten vorhandenen entry.json finden.
    Rückgabe: (ordnername, entry_dict) oder (None, None).
    Muss vor os.makedirs() für den neuen Entry-Ordner aufgerufen werden,
    sonst findet sie den eigenen, gerade erst angelegten leeren Ordner."""
    if not os.path.isdir(DATA_DIR):
        return None, None
    for name in sorted(os.listdir(DATA_DIR), reverse=True):
        path = os.path.join(DATA_DIR, name, "entry.json")
        if os.path.isfile(path):
            with open(path) as f:
                return name, json.load(f)
    return None, None


def _get_last_plausible_entry():
    """Forward-Pass über alle Entries; gibt letzten plausiblen zurück
    (ignoriert das gespeicherte 'plausible'-Feld, wertet nur value_raw/timestamp)."""
    if INITIAL_VALUE:
        last = {"value_raw": INITIAL_VALUE, "timestamp": INITIAL_VALUE_TIMESTAMP}
    else:
        last = None

    if not os.path.isdir(DATA_DIR):
        return last

    cutoff = datetime.now(timezone.utc) - timedelta(days=SEARCH_DAYS_FOR_PLAUSIBLE_DATA)
    for name in sorted(os.listdir(DATA_DIR)):
        try:
            dt = datetime.strptime(name, _FOLDER_FMT + "%z")
        except ValueError:
            continue
        if dt < cutoff:
            continue
        path = os.path.join(DATA_DIR, name, "entry.json")
        if not os.path.isfile(path):
            continue
        with open(path) as f:
            data = json.load(f)
        if _check_plausibility(data.get("value_raw"), data.get("timestamp"), last):
            last = data
    return last


def _check_plausibility(value_raw, current_ts, previous_entry) -> bool:
    """Prüft ob value_raw (Wh-Integer) gegen den Vorgänger plausibel ist:
    nicht rückwärts, und höchstens MAX_POWER_W × elapsed_min / 60 Wh mehr
    (dieselbe Formel wie das Schritt-Limit pro Frame)."""
    if not isinstance(value_raw, int):
        return False
    if previous_entry is None:
        return True

    prev_raw = previous_entry.get("value_raw")
    if not isinstance(prev_raw, int):
        return True  # Vorgänger selbst nicht verlässlich, kein Vergleich möglich

    try:
        prev_time = _parse_entry(previous_entry["timestamp"])
        curr_time = _parse_entry(current_ts)
    except (TypeError, ValueError, KeyError):
        return True

    elapsed_minutes = max((curr_time - prev_time).total_seconds() / 60, 1)
    max_allowed = MAX_POWER_W * elapsed_minutes / 60
    diff = value_raw - prev_raw
    return 0 <= diff <= max_allowed


# ---------------------------------------------------------------------------
# Schreiben (Hash-Modell B1: kein entry_hash/prev_hash mehr, s. Abschnitt 6)
# ---------------------------------------------------------------------------

def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def _write_entry(entry_dir: str, timestamp_str: str, value_wh: int,
                  plausible: bool, note: str = None) -> str:
    """Schreibt entry.json + verschiebt das Grenzfoto. Git trägt die
    Integrität, daher kein entry_hash/prev_hash mehr - nur image_hash als
    unveränderlicher Anker am Foto."""
    foto_dst = os.path.join(entry_dir, "foto.jpg")
    os.replace(KEEP_PHOTO_PATH, foto_dst)
    image_hash = _sha256_file(foto_dst)

    entry = {
        "timestamp": timestamp_str,
        "value_raw": value_wh,
        "plausible": plausible,
        "image_hash": image_hash,
    }
    if note:
        entry["note"] = note

    entry_file = os.path.join(entry_dir, "entry.json")
    with open(entry_file, "w") as f:
        json.dump(entry, f, indent=2)
    return entry_file


# ---------------------------------------------------------------------------
# Vorherigen Entry ggf. überschreiben (Abschnitt 7)
# ---------------------------------------------------------------------------

def _frame_idx_nearest(frames: list, target_dt: datetime):
    """Index des Frames, dessen 't' am dichtesten an target_dt liegt."""
    best_idx, best_diff = None, None
    for idx, frame in enumerate(frames):
        t = _parse_frame_t(frame["t"])
        diff = abs((t - target_dt).total_seconds())
        if best_diff is None or diff < best_diff:
            best_idx, best_diff = idx, diff
    return best_idx


def _resolve_tail_at(tail_names: list, mounted: list, target_idx: int):
    """Tail-Wert in Wh am letzten mounted-Punkt mit idx <= target_idx ablesen.
    'mounted' ist nach dem vollständigen Walk final - auch rückwirkend
    gekippte Punkte stecken schon korrekt drin."""
    period = _tail_period(tail_names)
    candidate = None
    for idx, abs_val in mounted:
        if idx <= target_idx:
            candidate = abs_val
        else:
            break
    if candidate is None:
        return None
    return candidate % period


def _maybe_overwrite_previous(frames: list, tail_names: list, mounted: list,
                               block: dict, block_names: list,
                               previous_folder: str, previous_entry: dict):
    """
    Berechnet den unmittelbar vorherigen Entry mit den jetzt verfügbaren
    Folgeframes neu (Ringpuffer spannt über zwei Fenster). Nur value_raw und
    note werden überschrieben; foto.jpg/image_hash bleiben unangetastet -
    das Foto ist und bleibt der unveränderliche Anker, der Wert eine
    revidierbare Annotation. Mit Hash-Modell B1 ist das folgenlos, weil keine
    Entry-Kette bricht; die Git-History selbst ist das Audit-Protokoll.

    Gibt True zurück, wenn tatsächlich überschrieben wurde (für den commit).
    """
    if previous_folder is None or previous_entry is None:
        return False

    try:
        prev_dt = _parse_entry(previous_entry["timestamp"])
    except (KeyError, ValueError):
        return False

    target_idx = _frame_idx_nearest(frames, prev_dt)
    if target_idx is None:
        return False

    tail_wh = _resolve_tail_at(tail_names, mounted, target_idx)
    if tail_wh is None:
        return False

    new_wh = _compose_wh(block, block_names, tail_wh)
    if new_wh is None:
        return False

    old_wh = previous_entry.get("value_raw")
    if new_wh == old_wh:
        return False  # nichts zu korrigieren

    log.info(
        "Vorheriger Entry %s wird korrigiert: %s Wh -> %s Wh",
        previous_entry["timestamp"], old_wh, new_wh,
    )

    entry_file = os.path.join(DATA_DIR, previous_folder, "entry.json")
    if not os.path.isfile(entry_file):
        return False

    updated = dict(previous_entry)
    updated["value_raw"] = new_wh
    updated["note"] = "value_revised"
    # plausible wird hier bewusst nicht neu bewertet (bräuchte den Vorgänger
    # DES Vorgängers) - get_last_plausible_entry() bestimmt das beim nächsten
    # Forward-Pass ohnehin korrekt neu.

    with open(entry_file, "w") as f:
        json.dump(updated, f, indent=2)

    return True


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------

def _git_commit_push(timestamp_str: str, entry_dir: str,
                      previous_folder: str = None, previous_overwritten: bool = False):
    subprocess.run(["git", "add", entry_dir], cwd=DATA_REPO_DIR, check=True)
    if previous_overwritten and previous_folder:
        prev_dir = os.path.join(DATA_DIR, previous_folder)
        subprocess.run(["git", "add", prev_dir], cwd=DATA_REPO_DIR, check=True)

    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=DATA_REPO_DIR)
    if diff.returncode == 0:
        log.info("Keine Änderungen zu committen.")
        return

    msg = f"feat: measurement {timestamp_str}"
    if previous_overwritten:
        msg += " (+ correction of previous entry)"
    subprocess.run(["git", "commit", "-m", msg], cwd=DATA_REPO_DIR, check=True)
    subprocess.run(["git", "push"], cwd=DATA_REPO_DIR, check=True)


# ---------------------------------------------------------------------------
# Reiner Kern: Frames -> Wert (keine Ein-/Ausgabe)
# ---------------------------------------------------------------------------

@dataclass
class ValueResult:
    """Ergebnis von compute_value().

    wh     : Wh-Integer am Grenzframe, None = kein Entry
    note   : z.B. "z_reconstructed_from_d6", sonst None
    reason : warum kein Wert (nur gesetzt, wenn wh None ist)
    Die übrigen Felder sind Zwischenergebnisse, die das Überschreiben des
    Vorgänger-Entries (Abschnitt 7) wiederverwendet.
    """
    wh: Optional[int] = None
    note: Optional[str] = None
    reason: Optional[str] = None
    tail_names: list = field(default_factory=list)
    mounted: list = field(default_factory=list)
    block: dict = field(default_factory=dict)
    block_names: list = field(default_factory=list)
    trace: list = field(default_factory=list)  # Treppen-Protokoll, nur Diagnose


def _frames_reader(frames: list) -> str:
    """Reader, der die Frames gelesen hat (Feld "reader" im Frame, sonst
    READER aus config.py)."""
    return (frames[-1].get("reader") if frames else None) or READER


def compute_value(frames: list,
                  gate_min_conf: Optional[int] = None,
                  kipp_after: int = KIPP_AFTER,
                  max_power_w: int = MAX_POWER_W,
                  lookback: int = CONSOLIDATE_LOOKBACK,
                  relative_confidence: bool = KIPP_RELATIVE_CONFIDENCE) -> ValueResult:
    """
    Wert in Wh am Grenzframe (= frames[-1]) aus dem Puffer berechnen.

    Reine Funktion: liest keine Dateien, ruft keine Kamera, schreibt nichts.
    Der Live-Pfad (consolidate) und der Replay-Prüfstand rufen dieselbe
    Funktion auf. Die Parameter haben die config-Werte als Default, damit der
    Prüfstand sie variieren kann. gate_min_conf (Tor 1) None =
    GATE_MIN_CONF des Readers, der die Frames gelesen hat.
    """
    if gate_min_conf is None:
        gate_min_conf = GATE_MIN_CONF[_frames_reader(frames)]

    # ── Carry-first: Tail-Breite + Treppe bestimmen (Abschnitt 1+2) ──────
    tail_names, mounted, _period, trace = _determine_tail(
        frames, gate_min_conf, kipp_after, max_power_w, relative_confidence,
    )
    block_names = [n for n in BOX_NAMES if n not in tail_names]
    log.info("Tail: %s  Block: %s", tail_names, block_names)

    result = ValueResult(tail_names=tail_names, mounted=mounted,
                         block_names=block_names, trace=trace)

    if not mounted:
        result.reason = "Kein solider Tail-Read im Puffer"
        return result

    cutoff_idx = max(0, len(frames) - lookback)
    if mounted[-1][0] < cutoff_idx:
        result.reason = (
            f"Letzter solider Tail-Read liegt außerhalb der letzten {lookback} Frames"
        )
        return result

    # ── Block voten ───────────────────────────────────────────────────────
    result.block = _vote_block(frames, block_names)
    log.info("Block-Vote: %s", result.block)

    # ── Grenzwert auflösen (direkt oder einstufig rekonstruiert) ─────────
    tail_wh, note = _resolve_grenz_tail(frames, tail_names, mounted,
                                        gate_min_conf)
    if tail_wh is None:
        result.reason = "Grenzwert nicht auflösbar (leeres Z, keine passende Rekonstruktion)"
        return result

    wh = _compose_wh(result.block, block_names, tail_wh)
    if wh is None:
        result.reason = "Block-Vote unvollständig"
        return result

    result.wh, result.note = wh, note
    return result


# ---------------------------------------------------------------------------
# Hauptablauf (Ein-/Ausgabe um den Kern herum)
# ---------------------------------------------------------------------------

def consolidate() -> None:
    from tick import tick  # Kamera/GPIO, nur im Live-Pfad

    now = datetime.now(timezone.utc)
    boundary = _floor_to_quarter(now)
    ts_folder = _fmt_folder(boundary)
    ts_entry = _fmt_entry(boundary)

    log.info("consolidate() start – Grenze %s", ts_entry)

    # ── Grenzframe + Grenzfoto erzwingen ─────────────────────────────────
    tick(keep_photo=True)

    # ── Puffer laden (voller Ringpuffer, spannt über ~2 Fenster) ────────
    frames = _load_frames()
    if not frames:
        log.warning("Puffer leer – kein Entry geschrieben.")
        return
    log.info("Puffer: %d Frames verfügbar.", len(frames))

    # ── Wert berechnen (reiner Kern) ─────────────────────────────────────
    result = compute_value(frames)
    if result.wh is None:
        log.warning("%s – kein Entry geschrieben.", result.reason)
        return
    wh_int, note = result.wh, result.note

    log.info(
        "Endstand: %d Wh (%.1f kWh)%s", wh_int, wh_int / 1000,
        f"  note: {note}" if note else "",
    )

    # ── Vorgänger + Plausibilität ─────────────────────────────────────────
    previous_folder, previous_entry = _get_previous_entry()  # vor makedirs()!
    last_plausible_entry = _get_last_plausible_entry()
    plausible = _check_plausibility(wh_int, ts_entry, last_plausible_entry)
    log.info("Plausibilität: %s", plausible)

    # ── Schreiben ─────────────────────────────────────────────────────────
    entry_dir = os.path.join(DATA_DIR, ts_folder)
    os.makedirs(entry_dir, exist_ok=True)

    entry_file = _write_entry(entry_dir, ts_entry, wh_int, plausible, note)
    log.info("Entry geschrieben: %s", entry_file)

    # ── Vorherigen Entry ggf. mit jetzt verfügbaren Folgeframes korrigieren ─
    previous_overwritten = _maybe_overwrite_previous(
        frames, result.tail_names, result.mounted, result.block,
        result.block_names, previous_folder, previous_entry,
    )

    _git_commit_push(ts_entry, entry_dir, previous_folder, previous_overwritten)
    log.info("Committed und gepusht: %s", ts_entry)


# ---------------------------------------------------------------------------
# Einstiegspunkt
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    from tick import _acquire_lock

    lock = _acquire_lock()
    if lock is None:
        log.info("Lock belegt – consolidate läuft noch. Beende.")
        sys.exit(0)

    try:
        consolidate()
    except Exception as e:
        log.exception("Unerwarteter Fehler in consolidate(): %s", e)
        sys.exit(1)
    finally:
        lock.close()
