"""Alta Badia — altabadia.org's live page (English HTML):
https://www.altabadia.org/en/open-lifts-snow-report-dolomites

It shows the same Dolomiti Superski data as dolomitisuperski.com, whose pages GitHub's
machines can't open (Cloudflare's "Just a moment..." check never lets them through).
The page has the snow heights ("Snow height on the mountain: 45 cm") and two lists, lifts and
slopes, of which it shows 12 rows; "Load more" asks the site for the next 12 (a form POST to
the list's data-action address with its content uid and the page number). `expand` downloads
every page of both lists and adds them to the page, so `parse` reads the whole lists.

Lift rows:  status icon (icon-checked-circle = open, icon-not-checked-circle = closed) | name |
            type ("Chairlift 6") | number | alert | season | hours ("08:30 - 16:15")
Slope rows: status icon | name | difficulty (easy / medium / difficult) | number | season
options: lifts / slopes = the lists' content uids (data-content-uid on the page).
"""

from __future__ import annotations

import re
from html import unescape

from bs4 import BeautifulSoup

from scraper.common import clean_hours, clean_text, lift, run, to_number, unique_names, NA
from scraper.parsers.dolomiti_superski import _lift_type

BASE = "https://www.altabadia.org"
GRADE = {"easy": "Blue", "medium": "Red", "difficult": "Black", "hard": "Black"}
PARAM = "tx_zeppelinlistdetailplugin_listdetailplugin"
MAX_PAGES = 30


def _state(tr) -> tuple[str, str]:
    icon = tr.select_one("svg.icon")
    classes = icon.get("class") or [] if icon else []
    if "icon-checked-circle" in classes:
        return "open", "open"
    if "icon-not-checked-circle" in classes:
        return "closed", "closed"
    return "unknown", " ".join(c for c in classes if c != "icon")


def _name(td) -> str:
    """The name cell without its tooltip ("Closed from 14/12/2026 for the Audi FIS Ski World Cup")."""
    for box in td.select(".info-box"):
        box.decompose()
    return clean_text(td.get_text(" "))


def expand(html: str, fetch, options: dict) -> str:
    """The page plus every page of its lift and slope lists, each in
    <div class="all-rows" data-uid="...">."""
    m = re.search(r'data-action="([^"]*action%5D=ajaxlist[^"]*)"', html)
    if not m:
        raise ValueError("no list address on the Alta Badia page")
    action = BASE + unescape(m.group(1))
    parts = []
    for uid in (options["lifts"], options["slopes"]):
        rows = []
        for page in range(1, MAX_PAGES + 1):
            text = fetch(action, f"{PARAM}%5Bcontent_uid%5D={uid}&{PARAM}%5Bp%5D={page}")
            found = re.findall(r'<tr class="f_entity-element">.*?</tr>', text, re.S)
            if not found:
                break
            rows += found
        parts.append(f'<div class="all-rows" data-uid="{uid}"><table>{"".join(rows)}</table></div>')
    return html.replace("</body>", "".join(parts) + "</body>") if "</body>" in html else html + "".join(parts)


def _rows(soup, uid):
    box = soup.select_one(f'.all-rows[data-uid="{uid}"]')
    if not box:
        raise ValueError(f"list {uid} wasn't downloaded")
    return box.select("tr.f_entity-element")


def parse(html: str, options: dict) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    lifts = []
    for tr in _rows(soup, options["lifts"]):
        tds = tr.find_all("td")
        if len(tds) < 7:
            continue
        status, raw = _state(tr)
        hours = clean_hours(tds[6].get_text(" "))
        lifts.append(lift(_name(tds[1]), raw, status=status, hours=hours,
                          lift_type=_lift_type(tds[2].get_text(" ")) or NA))
    runs = []
    for tr in _rows(soup, options["slopes"]):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        status, raw = _state(tr)
        runs.append(run(_name(tds[1]), raw, status=status,
                        grade=GRADE.get(clean_text(tds[2].get_text(" ")).lower())))
    if not lifts:
        raise ValueError("No lifts in the Alta Badia lift list")
    depth = None
    for item in soup.select(".snow-item"):
        title = clean_text(item.select_one(".title-box").get_text(" ")) if item.select_one(".title-box") else ""
        if "mountain" in title.lower() and item.select_one(".counter-box"):
            depth = to_number(item.select_one(".counter-box").get_text(" "))
    return {"source_updated": None, "snow_depth_cm": depth, "new_snow_cm": None, "temperature_c": None,
            "lifts": unique_names(lifts), "runs": unique_names(runs)}
