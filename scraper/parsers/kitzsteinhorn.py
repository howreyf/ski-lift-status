"""Kitzsteinhorn Kaprun (with Maiskogel and Lechnerberg) — three sources:

- data_url: the Intermaps feed behind the resort's interactive map
  (winter.intermaps.com/kitzsteinhorn/data?lang=en, JSON). Every lift and slope with its
  status ("open" / "closed" / "unknown"), type and difficulty, and when it was last updated
  (local time). The resort's own page only lists what is running, so the feed gives the totals.
- hours_url: the resort's "Ski Map & Opening Times" page. Today's hours of the lifts that run
  (closed lifts aren't listed). Optional: without it the lifts have no hours.
- snow_url: the "Weather & Webcams" page. Snow depth at three heights; we keep the highest
  (the glacier, 3,029 m).

Slope difficulty: easy = Blue, medium = Red, difficult = Black. The numbered freeride
"ski routes" (X1 ICE AGE ...) are marked orange in Austria, shown here as Expert.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from scraper.common import clean_hours, clean_text, guess_lift_type, lift, run, unique_names

TZ = ZoneInfo("Europe/Vienna")
STATUS = {"open": "open", "closed": "closed"}
GRADE = {"easy": "Blue", "medium": "Red", "difficult": "Black"}
SKI_ROUTE = 2617   # the feed's type for freeride ski routes
# The feed's lift types (its subtitles are vague: the Gipfelbahn, a cable car, is "Gondola lift")
TYPES = {1: "Eight", 2: "Ropeway", 13: "Pair", 15: "Train", 17: "Gondola", 20: "Gondola",
         23: "Gondola", 25: "Quad", 30: "Six", 31: "Surface lift", 32: "Gondola"}


def parse(text: str, options: dict) -> dict:
    data = json.loads(text)
    if not data.get("lifts"):
        raise ValueError("no lifts in the Intermaps feed")
    lifts = []
    for x in data["lifts"]:
        raw = x.get("status") or ""
        lifts.append(lift(x["popup"]["title"], raw, status=STATUS.get(raw, "unknown"),
                          lift_type=TYPES.get(x.get("type")) or guess_lift_type(x.get("subtitle"), x["popup"]["title"])))
    runs = []
    for x in data.get("slopes") or []:
        raw = x.get("status") or ""
        difficulty = x["popup"].get("difficulty") or (x["popup"].get("additional-info") or {}).get("difficulty")
        route = x["popup"].get("clients-sub-id") == SKI_ROUTE
        runs.append(run(x["popup"]["title"], raw, status=STATUS.get(raw, "unknown"),
                        grade=GRADE.get(difficulty), level="Expert" if route else None))
    stamp = data.get("lastUpdate")
    try:
        updated = datetime.fromisoformat(stamp).replace(tzinfo=TZ).isoformat() if stamp else None
    except ValueError:
        updated = None
    return {"source_updated": updated, "snow_depth_cm": None, "new_snow_cm": None,
            "lifts": unique_names(lifts), "runs": unique_names(runs)}


def hours_by_name(html: str) -> dict[str, str]:
    """{lift name: "08:15-16:45"} from the "Lift & Cable Car" tables (one per area tab):
    rows are Status | Name | Type | map | Opening hours | Info."""
    soup = BeautifulSoup(html, "html.parser")
    tables = soup.select('[id$="-lift"] .live-status__table-body')
    if not tables:
        raise ValueError("lift tables not found")
    out = {}
    for body in tables:
        for row in body.find_all("div", class_="live-status__table-row", recursive=False):
            cells = row.find_all("div", recursive=False)
            if len(cells) >= 5:
                name = clean_text(cells[1].get_text(" "))
                hours = clean_hours(cells[4].get_text(" "))
                if name and hours and hours != "N/A":
                    out[name] = hours
    return out


def apply_hours(parsed: dict, html: str, options: dict) -> None:
    hours = hours_by_name(html)
    for x in parsed["lifts"]:
        if x["name"] in hours:
            x["hours"] = hours[x["name"]]


def parse_snow(html: str, options: dict) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    best = None   # (height m, depth cm)
    for place in soup.select(".weather-table--snow .weather-table__location"):
        height = re.search(r"([\d.,]+)\s*m\b", place.get_text(" "))
        value = place.find_next_sibling(class_="weather-table__temperature")
        depth = re.search(r"(\d+)\s*cm", value.get_text(" ")) if value else None
        if height and depth:
            h = int(re.sub(r"[.,]", "", height.group(1)))
            if best is None or h > best[0]:
                best = (h, int(depth.group(1)))
    return {"snow_depth_cm": best[1] if best else None}
