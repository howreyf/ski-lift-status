"""Skicircus Saalbach Hinterglemm Leogang Fieberbrunn — saalbach.com's live page (English HTML):
https://www.saalbach.com/en/live-info/lifts-and-pistes

One page for the whole Skicircus, split into its three resorts (each reads only its part; the
page is downloaded once). Lifts are grouped by type (gondolas / chair lifts / t-bar lifts),
each with a code: a letter for its mountain and a number ("A1 Schattberg X-press I"):
    A Schattberg, B Zwölferkogel, C Hochalm, D Reiterkogel, G Bernkogel, H Kohlmais,
    I Schönleiten (Vorderglemm, Viehhofen)       -> Saalbach Hinterglemm
    E Reckmoos / TirolS, F Streuböden / Lärchfilzkogel / Doischberg  -> Fieberbrunn
    L Asitz / Steinberg                          -> Leogang
Slopes have only their number (difficulty: text-state-easy / -medium / -difficult); "ski
routes" (orange freeride routes) have none. Numbers by place, from the piste map:
1-99 and 145-199 Saalbach Hinterglemm, 100-144 Fieberbrunn, 200-299 Leogang.
options: lifts = mountain letters; slopes = number ranges ["1-99", "145-199"].
State: state-open ("operating") / state-close ("closed").
The page's header also has the snow depth in the valley, mid-station and top (Saalbach's):
the top one is used (options.snow: true; the other resorts don't report theirs).
No hours (the lifts' times are only in the app).
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from scraper.common import clean_text, guess_lift_type, lift, run, to_number, unique_names

GROUP_TYPES = {"gondolas": "Gondola", "t-bar lifts": "Surface lift"}
GRADE = {"easy": "Blue", "medium": "Red", "difficult": "Black"}
_CODE = re.compile(r"^([A-Z])\d")
_NUMBER = re.compile(r"^(\d+)")


def _in_ranges(number: str, ranges: list[str]) -> bool:
    m = _NUMBER.match(number)
    if not m:
        return False
    n = int(m.group(1))
    return any(int(lo) <= n <= int(hi) for lo, _, hi in (r.partition("-") for r in ranges))


def _state(row) -> tuple[str, str]:
    el = row.select_one(".state")
    classes = el.get("class") or [] if el else []
    raw = el.get("aria-label", "") if el else ""
    if "state-open" in classes:
        return "open", raw
    if "state-close" in classes:
        return "closed", raw
    return "unknown", raw


def _seats(name: str) -> str | None:
    m = re.search(r"(\d+)er\b", name)
    return {"2": "Pair", "3": "Triple", "4": "Quad", "6": "Six", "8": "Eight"}.get(m.group(1)) if m else None


def parse(html: str, options: dict) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    letters = set(options.get("lifts") or [])
    ranges = options.get("slopes") or []
    lifts, runs = [], []
    seen_lifts = set()
    for head in soup.select(".info-row--head"):
        group = clean_text(head.select_one("h4").get_text(" ")).lower() if head.select_one("h4") else ""
        is_lifts = "info-row--head-lift" in (head.get("class") or [])
        box = head.find_next_sibling()
        if box is None:
            continue
        for row in box.select(".info-row"):
            cell = row.select_one(".col-xs-10, .col-xs-8")   # code (+ name); some routes' number isn't in a span
            if cell is None:
                continue
            code_el = row.select_one(".fz16")
            code = clean_text(code_el.get_text(" ")) if code_el else clean_text(cell.get_text(" "))
            status, raw = _state(row)
            if is_lifts:
                if code_el is None:
                    continue
                m = _CODE.match(code)
                if not m or m.group(1) not in letters or code in seen_lifts:
                    continue
                seen_lifts.add(code)
                name = clean_text(cell.get_text(" "))[len(code):].strip()
                kind = GROUP_TYPES.get(group) or _seats(name) or guess_lift_type(group, name)
                lifts.append(lift(f"{code} {name}", raw, status=status, lift_type=kind))
            elif _in_ranges(code, ranges):
                grade = next((GRADE[c[len("text-state-"):]] for c in (code_el.get("class") or [] if code_el else [])
                              if c.startswith("text-state-") and c[len("text-state-"):] in GRADE), None)
                route = "ski route" in group   # 40a is a piste and a ski route
                runs.append(run(f"{code} (ski route)" if route else code, raw, status=status, grade=grade,
                                level="Expert" if route and not grade else None))
    if not lifts:
        raise ValueError("No lifts for this part of the Skicircus on the page")
    depth = None
    if options.get("snow"):
        for tr in soup.select(".weather__table tr"):
            if tr.select_one(".icon-snow"):
                cells = [to_number(td.get_text(" ")) for td in tr.find_all("td")]
                depth = next((c for c in reversed(cells) if c is not None), None)   # the top's
    return {"source_updated": None, "snow_depth_cm": depth, "new_snow_cm": None, "temperature_c": None,
            "lifts": unique_names(lifts), "runs": unique_names(runs)}
