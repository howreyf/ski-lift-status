"""Run steepness and length for the website's run lists, from steepness.yaml (entered by hand).

    python -m scraper.steepness

Reads steepness.yaml, matches each run name to the runs the scraper records for that resort
(by its English or original name, ignoring case and spacing), and writes
docs/data/runs/<resort id>.json: {"source": ..., "runs": {run name: {"avg": 18, "max": 35, "len": 1200}}}.
Names that match no run are listed so they can be corrected; files of resorts no longer in
steepness.yaml are removed. Degrees (avg_deg / max_deg) are converted to percent.
"""

from __future__ import annotations

import math
import sys

import yaml

from scraper.common import clean_text
from scraper.run import DATA_DIR, ROOT, _read_json, _write_json, load_config

INPUT = ROOT / "steepness.yaml"
OUT_DIR = DATA_DIR / "runs"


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
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    data = yaml.safe_load(INPUT.read_text(encoding="utf-8")) or {}
    known = {r["id"] for r in load_config()}
    problems = 0
    for rid, entry in data.items():
        if rid not in known:
            print(f"{rid}: no resort with this id in resorts.yaml")
            problems += 1
            continue
        runs = resort_runs(rid)
        out, unknown = convert(entry or {}, runs)
        _write_json(OUT_DIR / f"{rid}.json", {"source": (entry or {}).get("source", ""), "runs": out}, compact=True)
        print(f"{rid}: {len(out)} runs" + (f" ({len(runs)} published)" if runs else " (no run list to check against yet)"))
        for name in unknown:
            print(f"   no run called {name!r}: check the name on the website")
        problems += len(unknown)
    for f in OUT_DIR.glob("*.json"):
        if f.stem not in data:
            f.unlink()
            print(f"{f.stem}: removed (not in steepness.yaml)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
