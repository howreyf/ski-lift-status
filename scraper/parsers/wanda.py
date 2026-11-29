"""Changbaishan Wanda International Resort (Jilin, China) — https://www.wandaresorts.com/en/snow/
(English, plain HTML).

"Opening Of Cable Car And Ski Resort": a table of the cable cars (names in one row, business
hours in the next) and run tables under level headings (★ Primary, ★★ Intermediate,
★★★ Advanced, Park). Each cable car and run has an icon with data-open="1" (open) or "0".
The header's summary ("Cable Car 4/6 Open") isn't used: the per-lift icons are.
New snow: "Snowfall on the mountain" in the last 24 hours. Snow depth isn't published.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from scraper.common import clean_hours, clean_text, lift, run, to_number

GRADE = {"primary": "Green", "intermediate": "Blue", "advanced": "Black", "park": "Terrain park"}


def _open(cell) -> str | None:
    icon = cell.select_one("[data-open]") if cell else None
    return icon.get("data-open") if icon else None


def parse(html: str, options: dict) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    box = soup.select_one(".home-lcjxckfqk")
    if not box:
        raise ValueError("lift and run tables not found")

    lifts = []
    for table in box.select("table"):
        rows = table.select("tr")
        if not rows or "Cable car details" not in rows[0].get_text():
            continue
        names = rows[0].find_all("td")[1:]
        hours = rows[1].find_all("td")[1:] if len(rows) > 1 else []
        for i, cell in enumerate(names):
            name = clean_text(cell.get_text(" "))
            if not name:
                continue
            flag = _open(cell)
            h = clean_text(hours[i].get_text(" ")).replace("——", "-") if i < len(hours) else ""
            lifts.append(lift(name, "Open" if flag == "1" else "Closed",
                              status="open" if flag == "1" else "closed", hours=clean_hours(h)))
        break

    # Each level is a heading table (<th>★Primary Track</th>) followed by a table of its runs.
    runs, level = [], None
    for table in box.select(".table-li table, .table-inner table"):
        th = table.find("th")
        if th:
            low = clean_text(th.get_text()).lower()
            level = next((g for k, g in GRADE.items() if k in low), None)
            continue
        for tr in table.select("tr"):
            tds = tr.find_all("td")
            if len(tds) < 2 or _open(tds[0]) is None:
                continue
            name = re.sub(r"\s*Cable-Car$", "", clean_text(tds[0].get_text(" ")))  # two runs are labelled "...Cable-Car"
            flag = _open(tds[0])
            runs.append(run(name, clean_text(tds[1].get_text(" ")) or ("Open" if flag == "1" else "Closed"),
                            status="open" if flag == "1" else "closed", grade=level))

    # "Snowfall on the mountain  12cm Hours  35cm 7Days"
    m = re.search(r"Snowfall on the mountain\s*(\d+(?:\.\d+)?)\s*cm", clean_text(soup.get_text(" ")))
    return {"source_updated": None, "snow_depth_cm": None,
            "new_snow_cm": to_number(m.group(1)) if m else None, "lifts": lifts, "runs": runs}
