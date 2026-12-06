"""Kitzsteinhorn Kaprun (with Maiskogel and Lechnerberg) — three sources:

- data_url: the Intermaps feed behind the resort's interactive map
  (winter.intermaps.com/kitzsteinhorn/data?lang=en, JSON). Every lift and slope with its
  status ("open" / "closed" / "unknown"), type and difficulty, and when it was last updated
  (local time). The resort's own page only lists what is running, so the feed gives the totals.
- hours_url: the resort's "Ski Map & Opening Times" page. Today's hours of the lifts that run
  (closed lifts aren't listed). Optional: without it the lifts have no hours.
- snow_url: the "Weather & Webcams" page. Snow depth at three heights; we keep the highest
  (the glacier, 3,029 m).

Lifts and slopes are read by scraper/parsers/intermaps.py.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from scraper.common import clean_hours, clean_text
from scraper.parsers.intermaps import parse  # noqa: F401  (the data_url feed)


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
