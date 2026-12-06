"""Avoriaz — the Skiplan report avoriaz.com's pages fill their lift, slope and snow figures from:
https://backoffice.avoriaz.com/wp-json/api/avoriaz/get_digisnow
(a JSON string holding Skiplan's XML; French names).

    <DATEINFO>06/12/2026 14:52</DATEINFO>          local time of the report
    <ZONE nom="Sommet du domaine" reference="top"><CUMUL>145</CUMUL>   snow depth (cm), top
    <REMONTEE nom="TD6 LAC-INTRETS" etat="O" type="TSD" heuredeb="" heurefin=""/>
    <PISTE nom="BLEUE D'ARARE" etat="O" type="A" niveau="B"/>
etat: O open, F closed (H/P on walking paths and parks: not runs). Lift types: TPH cable car,
TC / TLC gondola, TSD detachable chair (seats in the name: TD6 / TS6 = six, TD4 = quad),
TS fixed chair (TS3 = triple), TK drag lift. Runs: only type A (alpine slopes) — not the
snowparks, boardercross, ski-touring, snowshoe, walking or cross-country trails.
niveau: V green, B blue, R red, N black. Hours are rarely given.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo

from scraper.common import clean_hours, lift, run, to_number, unique_names, NA

STATE = {"O": "open", "F": "closed"}
GRADE = {"V": "Green", "B": "Blue", "R": "Red", "N": "Black"}
SEATS = {"2": "Pair", "3": "Triple", "4": "Quad", "6": "Six", "8": "Eight"}
SMALL = {"du", "de", "des", "la", "le", "les", "aux", "au", "et"}
TYPES = {"TPH": "Ropeway", "TC": "Gondola", "TK": "Surface lift", "TAPIS": "Magic carpet"}


def _lift_type(kind: str, name: str) -> str:
    if kind in ("TSD", "TS"):
        m = re.match(r"T[SD]D?(\d)", name)
        return SEATS.get(m.group(1), "Chairlift") if m else "Chairlift"
    return TYPES.get(kind, NA)


def _name(raw: str) -> str:
    """'TD6 LAC-INTRETS' -> 'TD6 Lac-Intrets', "BLEUE D'ARARE" -> "Bleue d'Arare"."""
    words = []
    for w in raw.split():
        if re.match(r"^(T[A-Z]*\d|TK|TC|TLC|TPH|TS|TSD)$", w) or re.search(r"\d", w) and len(w) <= 4:
            words.append(w)   # lift type codes (TD6, TK, TPH, 3S) stay as they are
        else:
            words.append("-".join(p.capitalize() for p in w.lower().split("-")))
    text = " ".join(w.lower() if i and w.lower() in SMALL else w for i, w in enumerate(words))
    return re.sub(r"\b(D|L)'(\w)", lambda m: m.group(1).lower() + "'" + m.group(2).upper(), text)


def _hours(el) -> str:
    start, end = el.get("heuredeb") or "", el.get("heurefin") or ""
    return clean_hours(f"{start}-{end}") if start and end else NA


def parse(text: str, options: dict) -> dict:
    data = json.loads(text)
    root = ET.fromstring(data if isinstance(data, str) else data.get("xml", ""))
    lifts = [lift(_name(el.get("nom", "")), el.get("etat", ""), status=STATE.get(el.get("etat"), "unknown"),
                  hours=_hours(el), lift_type=_lift_type(el.get("type", ""), el.get("nom", "")))
             for el in root.iter("REMONTEE")]
    if not lifts:
        raise ValueError("no lifts in the Avoriaz report")
    runs = [run(_name(el.get("nom", "")), el.get("etat", ""), status=STATE.get(el.get("etat"), "unknown"),
                grade=GRADE.get(el.get("niveau") or ""))
            for el in root.iter("PISTE") if el.get("type") == "A"]
    depth = None
    for zone in root.iter("ZONE"):
        if zone.get("reference") == "top" and depth is None:
            depth = to_number(zone.findtext("CUMUL"))
    updated = None
    stamp = root.findtext("DATEINFO")
    if stamp:
        try:
            updated = datetime.strptime(stamp, "%d/%m/%Y %H:%M").replace(
                tzinfo=ZoneInfo(options.get("timezone", "Europe/Paris"))).isoformat()
        except ValueError:
            pass
    return {"source_updated": updated, "snow_depth_cm": depth, "new_snow_cm": None, "temperature_c": None,
            "lifts": unique_names(lifts), "runs": unique_names(runs)}
