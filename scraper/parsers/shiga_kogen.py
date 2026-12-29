"""Shiga Kogen — the JSON feed behind https://www.shigakogen.gr.jp/english/lift_information/
(https://system.shigakogen.gr.jp/api/lift). Since late December 2026 the page is a Vue app
(/lift_information/app.js) that fills its lists from this feed, so the page itself has no lifts.

Shiga Kogen is 18 linked ski areas. resorts.yaml splits them into five parts (Central,
Yakebitaiyama, Okushiga Kogen, Kumanoyu, Yokoteyama & Shibutoge), each a resort reading only
its areas (`options: {areas: [...]}`, the areas' English names without "SKI AREA"); the website
groups them as Shiga Kogen. Without `areas`, every area is read.

The feed: a list of areas, each {"name": {"ja", "en"}, "lift": [...], "course": [...],
"condition": {"weather", "temperature", "snow"}}. Lifts have a status code, type, and hours
(biztime); courses a status code and a level code. The codes' meanings are app.js's tables
(LIFT_STATUS_MAPS, COURSE_STATUS_MAPS, LV_MAPS); their English labels are kept as `raw`.
"Opening Soon" is read as closed: early in the season it means "not open yet".
Each area reports its own temperature and snowfall but no snow depth, so we record the coldest
area temperature (about the highest point) and the biggest snowfall. An area with no weather
entered (code 0) or "In Preparation" (6) shows 0 °C and 0 cm as placeholders: skipped.
"""

from __future__ import annotations

import json

from scraper.common import clean_hours, clean_text, lift, run, to_number, unique_names

LIFT_STATUS = {1: ("Operating", "open"), 2: ("Not Operating", "closed"), 3: ("Opening Soon", "closed"),
               4: ("Closed", "closed"), 5: ("Weather Pending", "hold")}
COURSE_STATUS = {1: ("Fully Open", "open"), 2: ("Partially Open", "partial"), 3: ("Weather Pending", "unknown"),
                 4: ("Not Open", "closed"), 5: ("Opening Soon", "closed"), 6: ("Closed", "closed")}
LEVELS = {1: "Beginner", 2: "Intermediate", 3: "Advanced"}
NO_WEATHER = {0, 6}   # nothing entered / "In Preparation"


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _en(names: dict | None) -> str:
    names = names or {}
    return clean_text(names.get("en") or names.get("ja"))


def parse(text: str, options: dict) -> dict:
    data = json.loads(text)
    if not isinstance(data, list) or not data:
        raise ValueError("no ski areas in the Shiga Kogen feed")
    wanted = {a.upper() for a in options.get("areas") or []}
    lifts, runs, temps, snowfalls = [], [], [], []
    for area in data:
        title = _en(area.get("name")).upper().replace(" SKI AREA", "")
        if wanted and title not in wanted:
            continue
        for x in area.get("lift") or []:
            raw, status = LIFT_STATUS.get(_int(x.get("status")), ("", "unknown"))
            times = x.get("biztime") or {}
            lifts.append(lift(_en(x.get("name")), raw, name_en=_en(x.get("name")), status=status,
                              hours=clean_hours(f"{times.get('open', '')}-{times.get('close', '')}"),
                              type_text=_en(x.get("type"))))
        for x in area.get("course") or []:
            raw, status = COURSE_STATUS.get(_int(x.get("status")), ("", "unknown"))
            runs.append(run(_en(x.get("name")), raw, status=status,
                            level=LEVELS.get(_int(x.get("lv")))))
        cond = area.get("condition") or {}
        if _int(cond.get("weather")) not in NO_WEATHER:
            if (t := to_number(cond.get("temperature"))) is not None:
                temps.append(t)
            if (s := to_number(cond.get("snow"))) is not None:
                snowfalls.append(s)
    if wanted and not lifts:
        raise ValueError(f"none of the areas {sorted(wanted)} in the Shiga Kogen feed")
    return {
        "source_updated": None,
        "snow_depth_cm": None,
        "new_snow_cm": max(snowfalls) if snowfalls else None,
        "temperature_c": min(temps) if temps else None,
        "lifts": unique_names(lifts),
        "runs": unique_names(runs),  # "Yokoteyama Queen 6th Gelende" is listed twice
    }
