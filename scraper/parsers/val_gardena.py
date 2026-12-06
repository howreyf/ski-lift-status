"""Val Gardena / Alpe di Siusi — valgardena.it's own live pages (English HTML).

They show the same Dolomiti Superski data as dolomitisuperski.com, whose pages GitHub's
machines can't open (Cloudflare's "Just a moment..." check never lets them through):
    url       .../slopes-ski-lifts/open-lifts/   every lift (open or not), a section per place
              ("Selva - Dantercepies" ...). It also has the neighbouring areas (Val di Fassa,
              Alta Badia, Arabba ...) and a Sellaronda summary: only options.places are kept.
    runs_url  .../slopes-ski-lifts/open-slopes/  every slope of Val Gardena, a section per place
Each row: a state icon titled "opened" / "closed", the name, the type ("Chairlift 6 with
canopy"), the season and the hours (written by a small script: "08:30 - 16:30"). Slopes have
their difficulty in a script too (slopetype = 'easy' / 'medium' / 'hard').
No snow depth is published on valgardena.it.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from scraper.common import clean_hours, clean_text, lift, run, unique_names, NA
from scraper.parsers.dolomiti_superski import GRADE, _lift_type

STATE = {"opened": "open", "closed": "closed"}
_HOURS = re.compile(r'var time = parseInt\("[^"]*"\);\s*if \(time\) \{\s*document\.write\("<b>([^<]*)</b>"\)')
_SLOPETYPE = re.compile(r"var slopetype = '(\w+)'")


def _sections(soup):
    """(place, row) for every row under a caption in the page's tables."""
    for table in soup.select(".row-table"):
        place = None
        for row in table.find_all(recursive=False):
            if "row-caption" in (row.get("class") or []):
                place = clean_text(row.get_text(" "))
            elif "row-header" not in (row.get("class") or []):
                yield place, row


def parse(html: str, options: dict) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    places = set(options.get("places") or [])
    lifts = []
    for place, row in _sections(soup):
        if places and place not in places:
            continue
        name_box = row.select_one(".name div")
        state = row.select_one(".state span[data-bs-title]")
        if not name_box or not name_box.b or not state:
            continue
        name = clean_text(name_box.b.get_text(" "))
        type_text = clean_text(name_box.get_text(" "))[len(name):].strip()
        if "skibus" in type_text.lower() or name.lower().startswith("skibus"):
            continue
        times = row.select_one(".openingtimes")
        m = _HOURS.search(times.decode()) if times else None
        hours = clean_hours(m.group(1)) if m else NA
        if hours == "00:00-00:00":   # no hours given
            hours = NA
        raw = clean_text(state["data-bs-title"])
        lifts.append(lift(name, raw, status=STATE.get(raw.lower(), "unknown"), hours=hours,
                          lift_type=_lift_type(type_text)))
    if not lifts:
        raise ValueError("No lifts in the valgardena.it lift list")
    return {"source_updated": None, "snow_depth_cm": None, "new_snow_cm": None, "temperature_c": None,
            "lifts": unique_names(lifts), "runs": []}


def parse_runs(html: str, options: dict) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    runs = []
    for place, row in _sections(soup):
        if place is None:   # the Sellaronda tours above the lists
            continue
        name, state = row.select_one(".name"), row.select(".state-label span")
        if not name or not state:
            continue
        raw = clean_text(state[-1].get_text(" "))
        m = _SLOPETYPE.search(row.decode())
        runs.append(run(name.get_text(" "), raw, status=STATE.get(raw.lower(), "unknown"),
                        grade=GRADE.get(m.group(1)) if m else None))
    if not runs:
        raise ValueError("No slopes in the valgardena.it slope list")
    return unique_names(runs)
