"""Run steepness and length entered by hand in steepness.yaml (e.g. a resort's own published
figures): reading and matching them to the resort's runs. Degrees (avg_deg / max_deg) are
converted to percent.

The website's run files (docs/data/runs/<id>.json) are written by scraper/run_details.py,
which combines these with the run details spreadsheet and estimates; `python -m
scraper.steepness` runs that.
"""

from __future__ import annotations

import math
import sys

import yaml

from scraper.common import clean_text
from scraper.run import DATA_DIR, ROOT, _read_json

INPUT = ROOT / "steepness.yaml"


def pct(value: float | None, degrees: float | None) -> float | None:
    """A steepness in percent, given in percent or in degrees (45° = 100%)."""
    if value is not None:
        return round(float(value), 1)
    if degrees is not None:
        return round(math.tan(math.radians(float(degrees))) * 100, 1)
    return None


def _key(name: str) -> str:
    return clean_text(name).casefold()


def resort_runs(rid: str) -> list[dict]:
    """The run names recorded for the resort (from its small "now" file)."""
    now = _read_json(DATA_DIR / "now" / f"{rid}.json")
    return (now.get("live") or {}).get("runs") or (now.get("record") or {}).get("runs") or []


def convert(entry: dict, runs: list[dict]) -> tuple[dict, list[str]]:
    """{run name: {avg, max}} keyed by the scraper's run name, and the names that matched nothing."""
    by_name = {}
    for r in runs:
        for n in (r.get("name"), r.get("name_en")):
            if n:
                by_name.setdefault(_key(n), r["name"])
    out, unknown = {}, []
    for name, v in (entry.get("runs") or {}).items():
        v = v or {}
        length = v.get("length", v.get("len"))
        figures = {k: x for k, x in (("avg", pct(v.get("avg"), v.get("avg_deg"))),
                                      ("max", pct(v.get("max"), v.get("max_deg"))),
                                      ("len", round(float(length)) if length is not None else None)) if x is not None}
        target = by_name.get(_key(str(name)))
        if target is None and runs:
            unknown.append(str(name))
            continue
        if figures:
            out[target or str(name)] = figures
    return out, unknown


def main(argv: list[str]) -> int:
    from scraper import run_details
    return run_details.main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
