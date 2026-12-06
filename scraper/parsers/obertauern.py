"""Obertauern — two sources:

- data_url: the Intermaps feed behind the resort's slope map
  (winter.intermaps.com/obertauern/data?lang=en): every lift and slope, read by
  scraper/parsers/intermaps.py. The resort's own lift page (`url`) lists the lifts' status
  but not the slopes, and no lift has its own hours (the whole resort: 9:00-16:00).
- snow_url: marker-api.json, the small JSON file obertauern.com fills its pages' numbers from:
  "SNOW_HEIGHT_BERG": "55 cm" (mountain), "SNOW_NEW24": "0 cm" (last 24 hours).
"""

from __future__ import annotations

import json

from scraper.common import to_number
from scraper.parsers.intermaps import parse  # noqa: F401  (the data_url feed)


def parse_snow(text: str, options: dict) -> dict:
    markers = json.loads(text).get("markers") or {}
    if "SNOW_HEIGHT_BERG" not in markers:
        raise ValueError("no snow depth in marker-api.json")
    return {"snow_depth_cm": to_number(markers.get("SNOW_HEIGHT_BERG")),
            "new_snow_cm": to_number(markers.get("SNOW_NEW24"))}
