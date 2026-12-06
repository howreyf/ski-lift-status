"""Dolomiti Superski areas — https://www.dolomitisuperski.com/en/live-info/ (English HTML).

The site is behind a Cloudflare check, so it's fetched with a browser (fetch: browser).
Three pages per area (resorts.yaml):
    url        live-info/lifts/<area>        lifts: a table per place (Selva - Dantercepies ...)
                                             No | Lift name | Type | State | Season | Opening hours
    runs_url   live-info/open-slopes/<area>  slopes: a table per place
                                             difficulty (easy / medium / hard) | Slope name | State | Season
    snow_url   areas/<area>                  snow height on the mountain and in the valley
The lifts page also has the summer lifts (a hidden "summer" section); only the winter section
is read. A lift's or slope's state is "Open" or "Closed" (closed too before its season starts).
Skibus rows aren't lifts and are left out.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from scraper.common import clean_hours, clean_text, lift, run, to_number, unique_names, NA

GRADE = {"easy": "Blue", "medium": "Red", "hard": "Black", "difficult": "Black"}   # Italian piste colours
SEATS = {"1": "Single", "2": "Pair", "3": "Triple", "4": "Quad", "6": "Six", "8": "Eight"}
TYPES = {"gondola": "Gondola", "cable car": "Ropeway", "telemix": "Gondola", "ski lift": "Surface lift",
         "moving carpet": "Magic carpet", "3s cable car": "Ropeway", "cable railway": "Train", "underground ropeway": "Train"}


def _lift_type(text: str) -> str:
    """'Chairlift 6 with canopy' -> Six, 'Cable car' -> Ropeway, 'Ski lift' -> Surface lift."""
    t = clean_text(text).lower()
    if m := re.match(r"chairlift\s*(\d)", t):
        return SEATS.get(m.group(1), "Chairlift")
    return next((v for k, v in TYPES.items() if t.startswith(k)), NA)


def _rows(scope):
    """(place, row) for every row of every table in `scope`."""
    for table in scope.select("table.itemsTableList"):
        heading = table.find_previous(["h2", "h3", "h4"])
        for tr in table.select("tbody tr"):
            yield (clean_text(heading.get_text(" ")) if heading else ""), tr


def _state(tr) -> str:
    el = tr.select_one("p.status")
    return clean_text(el.get_text(" ")) if el else ""


def parse(html: str, options: dict) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    lifts = []
    containers = soup.select(".itemsNameContainer_winter") or [soup]   # not the summer lifts
    for _, tr in (row for c in containers for row in _rows(c)):
        name_el, type_el = tr.select_one("p.title"), tr.select_one("p.type-lift")
        if not name_el:
            continue
        type_text = clean_text(type_el.get_text(" ")) if type_el else ""
        if type_text.lower() == "skibus":
            continue
        tds = tr.find_all("td")
        hours = clean_hours(tds[-1].get_text(" ")) if tds else NA
        if hours == "00:00-00:00":   # no hours given
            hours = NA
        lifts.append(lift(clean_text(name_el.get_text(" ")), _state(tr), hours=hours, lift_type=_lift_type(type_text)))
    if not lifts:
        raise ValueError("No lift tables on the Dolomiti Superski lifts page")
    return {"source_updated": None, "snow_depth_cm": None, "new_snow_cm": None, "temperature_c": None,
            "lifts": unique_names(lifts), "runs": []}


def parse_runs(html: str, options: dict) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    runs = []
    for _, tr in _rows(soup):
        name_el = tr.select_one("p.title")
        if not name_el:
            continue
        level = tr.select_one("p.level")
        key = next((c for c in (level.get("class") or []) if c in GRADE), None) if level else None
        runs.append(run(clean_text(name_el.get_text(" ")), _state(tr), grade=GRADE.get(key)))
    if not runs:
        raise ValueError("No slope tables on the Dolomiti Superski slopes page")
    return unique_names(runs)


def parse_snow(html: str, options: dict) -> dict:
    """Snow height from the area page: "80 cm – Mountain" / "40 cm – Valley" (the mountain's)."""
    soup = BeautifulSoup(html, "html.parser")
    depths = {}
    for p in soup.select(".weather-box p"):
        m = re.match(r"(\d+)\s*cm\s*[–-]\s*(\w+)", clean_text(p.get_text(" ")))
        if m:
            depths[m.group(2).lower()] = to_number(m.group(1))
    # Cortina shows "0 cm" on the mountain and in the valley with slopes open: not reported.
    if not any(depths.values()):
        return {"snow_depth_cm": None}
    return {"snow_depth_cm": depths.get("mountain", depths.get("valley"))}
