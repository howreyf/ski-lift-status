"""Dolomiti Superski areas via dolomitesonski.com (a third-party site) — used for Cortina d'Ampezzo.

dolomitisuperski.com refuses GitHub's machines most of the time (Cloudflare's "Just a
moment..." check), and Cortina's own sites only embed those pages. dolomitesonski.com shows
the same Dolomiti Superski data (its area id: DSS_SKIAREA_1) and puts it in the page as JSON:
    <script type="application/json" class="dos-vm">{"updated": "2026-12-10T10:20:35+00:00",
      "lifts": [{"name": "5 Torri", "type": {"k": "chair", "l": "chairN", "n": "4"}, "open": true,
                 "s": {"opens": "09:00", "closes": "16:30", ...}}, ...],
      "slopes": [{"name": "Averau", "d": "b", "open": false, ...}, ...]}
Lift names are Dolomiti Superski's. Lift type "lift" (no detail) is used for the cable cars
(Funivia Faloria, Falzarego - Lagazuoi, the Freccia nel Cielo sections). Slope difficulty:
b blue, r red, k black. No snow depth.
"""

from __future__ import annotations

import json
import re

from scraper.common import clean_hours, lift, run, unique_names, NA

SEATS = {"1": "Single", "2": "Pair", "3": "Triple", "4": "Quad", "6": "Six", "8": "Eight"}
KINDS = {"gondola": "Gondola", "drag": "Surface lift", "carpet": "Magic carpet", "cablecar": "Ropeway"}
GRADE = {"b": "Blue", "r": "Red", "k": "Black"}
_BLOB = re.compile(r'<script type="application/json" class="dos-vm">(.*?)</script>', re.S)


def _lift_type(t: dict) -> str:
    if t.get("l") == "chairN":
        return SEATS.get(str(t.get("n")), "Chairlift")
    if t.get("l") == "lift":   # the site's word for the cable cars
        return "Ropeway"
    return KINDS.get(t.get("k"), NA)


def _hours(s: dict | None) -> str:
    s = s or {}
    return clean_hours(f"{s['opens']}-{s['closes']}") if s.get("opens") and s.get("closes") else NA


def parse(html: str, options: dict) -> dict:
    m = _BLOB.search(html)
    if not m:
        raise ValueError("no area data (dos-vm JSON) on the dolomitesonski.com page")
    data = json.loads(m.group(1))
    lifts = [lift(x["name"], "open" if x.get("open") else "closed", status="open" if x.get("open") else "closed",
                  hours=_hours(x.get("s")), lift_type=_lift_type(x.get("type") or {}))
             for x in data.get("lifts") or []]
    if not lifts:
        raise ValueError("no lifts in the dolomitesonski.com area data")
    runs = [run(x["name"], "open" if x.get("open") else "closed", status="open" if x.get("open") else "closed",
                grade=GRADE.get(x.get("d")))
            for x in data.get("slopes") or []]
    return {"source_updated": data.get("updated"), "snow_depth_cm": None, "new_snow_cm": None,
            "temperature_c": None, "lifts": unique_names(lifts), "runs": unique_names(runs)}
