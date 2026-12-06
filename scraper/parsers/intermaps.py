"""Intermaps feeds — the data behind many Alpine resorts' interactive maps
(winter.intermaps.com/<map name>/data?lang=en, JSON). Used as `data_url` by resorts whose own
pages don't list every lift and slope (Kitzsteinhorn, Obertauern).

Each lift and slope has a status ("open" / "closed" / "unknown"), a type and, for slopes, a
difficulty; `lastUpdate` is local time (options.timezone, default Europe/Vienna). No hours.

Slope difficulty: easy = Blue, medium = Red, difficult = Black. Freeride "ski routes" are
marked orange in Austria, shown here as Expert.
"""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from scraper.common import guess_lift_type, lift, run, unique_names

STATUS = {"open": "open", "closed": "closed"}
GRADE = {"easy": "Blue", "medium": "Red", "difficult": "Black"}
SKI_ROUTE = 2617   # the feed's type for freeride ski routes
# The feed's lift types (its subtitles are vague: Kitzsteinhorn's Gipfelbahn, a cable car, is "Gondola lift")
TYPES = {1: "Eight", 2: "Ropeway", 13: "Pair", 15: "Train", 17: "Gondola", 20: "Gondola", 21: "Magic carpet",
         23: "Gondola", 25: "Quad", 30: "Six", 31: "Surface lift", 32: "Gondola"}


def parse(text: str, options: dict) -> dict:
    data = json.loads(text)
    if not data.get("lifts"):
        raise ValueError("no lifts in the Intermaps feed")
    lifts = []
    for x in data["lifts"]:
        raw = x.get("status") or ""
        name = x["popup"]["title"]
        lifts.append(lift(name, raw, status=STATUS.get(raw, "unknown"),
                          lift_type=TYPES.get(x.get("type")) or guess_lift_type(x.get("subtitle"), name)))
    runs = []
    for x in data.get("slopes") or []:
        raw = x.get("status") or ""
        popup = x["popup"]
        difficulty = popup.get("difficulty") or (popup.get("additional-info") or {}).get("difficulty")
        route = popup.get("clients-sub-id") == SKI_ROUTE
        runs.append(run(popup["title"], raw, status=STATUS.get(raw, "unknown"),
                        grade=GRADE.get(difficulty), level="Expert" if route and not difficulty else None))
    stamp = data.get("lastUpdate")
    try:
        tz = ZoneInfo(options.get("timezone", "Europe/Vienna"))
        updated = datetime.fromisoformat(stamp).replace(tzinfo=tz).isoformat() if stamp else None
    except ValueError:
        updated = None
    return {"source_updated": updated, "snow_depth_cm": None, "new_snow_cm": None,
            "lifts": unique_names(lifts), "runs": unique_names(runs)}
