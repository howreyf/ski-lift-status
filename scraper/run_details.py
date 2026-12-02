"""Run details for the website's run lists: number, difficulty, length, steepness.

    python -m scraper.run_details            # import the spreadsheet, write docs/data/runs/<id>.json
    python -m scraper.run_details --report   # also list every match, not just the problems
    python -m scraper.run_details --levels   # only rewrite docs/data/run_levels.json from the files

Where each value comes from, in order:
    difficulty   1. the resort's status page (what the scraper records)
                 2. the spreadsheet (run_details.yaml: `sheet`)
                 3. "Terrain park" for runs named as one (snow park, half pipe)
                 4. inferred from the run's steepness and the country's usual grading
                    (marked "unofficial" on the website)
    steepness    1. the spreadsheet, or steepness.yaml (figures entered by hand)
                 2. estimated from OpenStreetMap run lines and terrain heights
                    (scraper/steepness_estimate.py; marked "estimate" on the website)
    length, run number: the spreadsheet

The difficulties found here (2 to 4) are also collected in docs/data/run_levels.json, which
the website adds to every run it loads (the resort page's grade circles, the Resorts tab,
sorting by difficulty, Historical and Compare), not only to the runs lists.

A spreadsheet row can cover several runs on the status page (e.g. Rusutsu's "Bambi" =
"Bambi - Upper Zone" + "Bambi - Lower Zone"): it becomes a group, shown on the website as
one run with its parts in a dropdown. Groups are found from names that start the same way,
from "A & B" / "A + B" rows, or from `aliases` in run_details.yaml.
"""

from __future__ import annotations

import contextlib
import csv
import io
import math
import re
import sys
import unicodedata

import requests
import yaml

from scraper.common import GRADE_NAMES, clean_text, level_en
from scraper.run import DATA_DIR, ROOT, _read_json, _write_json, load_config

CONFIG = ROOT / "run_details.yaml"
MANUAL = ROOT / "steepness.yaml"
OUT_DIR = DATA_DIR / "runs"
LEVELS_FILE = DATA_DIR / "run_levels.json"
LEVEL_ORDER = ["First timer", "Beginner", "Intermediate", "Advanced", "Expert"]
SEGMENT_WORDS = re.compile(r"^(upper|lower|middle|top|bottom|[a-e]|[1-9]|\d+(st|nd|rd|th))+$")


# ---------------------------------------------------------------- reading the sheet

def _num(text: str) -> float | None:
    """'1,200 m' -> 1200, '34.4' -> 34.4, '18°' -> 18, '1.2 km' -> 1200, '—' / 'N/A' -> None.
    A range ('3,500m–4,500m') gives its middle; '*' marks are ignored."""
    t = clean_text(text).replace(",", "").replace("~", "")
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", t)]
    if not nums:
        return None
    value = sum(nums[:2]) / len(nums[:2]) if re.search(r"\d\s*[–-]\s*\d", t) else nums[0]
    return value * 1000 if "km" in t.lower() else value


def sheet_rows(text: str, sections: dict[str, str]) -> dict[str, list[dict]]:
    """{resort id: [{no, name, level, len, avg, max}]} from the sheet's CSV.

    A heading row (text in the first cell only) mapped in `sections` starts that resort's rows;
    other headings (a resort's zones, notes) keep the current resort. A column header row
    ("#", "Name", ...) with no heading at all since the last runs starts an unnamed block,
    keyed "?1", "?2"...: assign_blocks() gives it to the resort whose runs it matches."""
    out: dict[str, list[dict]] = {}
    rid = None
    heading_since = True   # a heading (or the start) since the last data row
    blocks = 0
    for r in csv.reader(io.StringIO(text)):
        cells = [c.strip() for c in r] + [""] * 8
        first = cells[0]
        if first and not any(cells[1:8]):
            low = first.lower()
            hit = next((v for k, v in sections.items() if low.startswith(k)), None)
            if hit:
                rid = hit
            heading_since = True
            continue
        if first in ("#", "No.", "No") and cells[1].lower().startswith(("name", "run")):
            if not heading_since:
                blocks += 1
                rid = f"?{blocks}"
            continue
        no = first if re.fullmatch(r"\d+[A-Za-z]*", first) else None
        if not rid or not cells[1] or not (no or first in ("–", "-", "—")):
            continue
        heading_since = False
        avg, mx, avg_deg, max_deg = (_num(c) for c in cells[4:8])
        if avg is None and avg_deg is not None:
            avg = round(math.tan(math.radians(avg_deg)) * 100, 1)
        if mx is None and max_deg is not None:
            mx = round(math.tan(math.radians(max_deg)) * 100, 1)
        if avg is not None and mx is not None and mx < avg:  # a marked typo in the sheet (e.g. Tomamu's Sunshine)
            avg = None
        out.setdefault(rid, []).append({"no": int(no) if no and no.isdigit() else no, "name": cells[1],
                                        "level": cells[2], "len": _num(cells[3]), "avg": avg, "max": mx})
    return out


def assign_blocks(rows: dict[str, list[dict]], runs_of: dict[str, list[dict]], aliases: dict) -> None:
    """Give each unnamed block ("?1"...) to the resort whose runs match most of its rows."""
    for key in [k for k in rows if k.startswith("?")]:
        block = rows.pop(key)
        best, score = None, 0
        for rid, runs in runs_of.items():
            found, _ = match_rows(block, runs, aliases.get(rid) or {})
            if len(found) > score:
                best, score = rid, len(found)
        if best and score >= len(block) / 2:
            print(f"rows under no heading ({block[0]['name']!r}...): {best}, {score} of {len(block)} matched")
            rows.setdefault(best, []).extend(block)
        else:
            print(f"rows under no heading ({block[0]['name']!r}...): no resort matches; add a heading in the sheet")


# ---------------------------------------------------------------- matching names

_DROP = re.compile(r"\b(course|courses|slope|gelende|gelaande|trail|run|section|zone|the|ski|area)(?![a-z])")
_SYNONYMS = [("dateyama", "tateyama"), ("takamgahara", "takamagahara"), ("biginner", "beginner"),
             ("4rd", "4th"), ("conn.", "connection"), ("youtei", "yotei"), ("hotalu", "hotaru"),
             ("sibutoge", "shibutoge"), ("’", "'"), ("°deg", "°"), ("deg ", "° ")]


def norm(name: str, keep_brackets: bool = True) -> str:
    s = unicodedata.normalize("NFKC", clean_text(name)).lower()
    for a, b in _SYNONYMS:
        s = s.replace(a, b)
    if not keep_brackets:
        s = re.sub(r"\([^)]*\)", " ", s)
    s = _DROP.sub(" ", s)
    return re.sub(r"[^0-9a-zぁ-んァ-ヶ一-龥]+", "", s)


def _keys(name: str) -> set[str]:
    return {k for k in (norm(name), norm(name, keep_brackets=False)) if k}


def match_rows(rows: list[dict], runs: list[dict], aliases: dict) -> tuple[dict, list[str]]:
    """{sheet row index: [run names]} and the sheet names that matched nothing."""
    index: dict[str, list[str]] = {}
    full: dict[str, list[str]] = {}   # names with their brackets, for exact matches
    # a first word most runs share is the area's name ("Kumanoyu 1st Course"): the sheet
    # usually leaves it out, so names are also indexed without it
    firsts = [(r.get("name_en") or r["name"]).split(" ")[0] for r in runs]
    common = {w for w in set(firsts) if len(w) > 3 and firsts.count(w) >= max(3, len(runs) * 0.15)}
    for r in runs:
        en = r.get("name_en") or ""
        short = en.split(" ", 1)[1] if en.split(" ")[0] in common and " " in en else ""
        for n in (r["name"], en, short):
            for k in _keys(n):
                index.setdefault(k, [])
                if r["name"] not in index[k]:
                    index[k].append(r["name"])
            if norm(n):
                full.setdefault(norm(n), [])
                if r["name"] not in full[norm(n)]:
                    full[norm(n)].append(r["name"])
    names = {r["name"] for r in runs} | {r.get("name_en") for r in runs}
    by_en = {r.get("name_en"): r["name"] for r in runs}
    taken: set[str] = set()
    found: dict[int, list[str]] = {}
    missing: list[str] = []

    def single(name: str) -> str | None:
        exact = {h for h in full.get(norm(name), []) if h not in taken}  # brackets and all
        if len(exact) == 1:
            return exact.pop()
        hits = {h for k in _keys(name) for h in index.get(k, []) if h not in taken}
        if len(hits) == 1:
            return hits.pop()
        # one name ends with the other ("Umanose" ~ "Kumanoyu Umanose Course", "Shirakaba Sun Shine" ~ "Sun Shine")
        k = norm(name, keep_brackets=False)
        if len(k) >= 4:
            ends = {h for key, hs in index.items() if key.endswith(k) or (len(key) >= 5 and k.endswith(key))
                    for h in hs if h not in taken}
            if len(ends) == 1:
                return ends.pop()
        return None

    def parts(name: str) -> list[str]:
        """Runs whose names are this name plus a part word (upper / lower / A / B ...)."""
        k = norm(name, keep_brackets=False)
        if len(k) < 3 or bases.count(k) > 1:   # other rows share this base ("Queen 6th" and "Queen 6th (Showa)")
            return []
        hits = []
        for key, hs in index.items():
            if key.startswith(k) and key != k and SEGMENT_WORDS.match(key[len(k):]):
                hits += [h for h in hs if h not in taken and h not in hits]
        return hits if len(hits) >= 2 else []

    bases = [norm(row["name"], keep_brackets=False) for row in rows]
    for i, row in enumerate(rows):
        name = row["name"]
        alias = aliases.get(name)
        if alias:
            targets = [alias] if isinstance(alias, str) else list(alias)
            got = [by_en.get(t, t) for t in targets if t in names]
            if len(got) == len(targets):
                found[i] = got
                taken.update(got)
            else:
                missing.append(f"{name} (alias not found: {targets})")
    # single runs first, again and again while that settles more rows (a name that fits two
    # runs can fit one once the other is matched), then runs made of several sections
    todo = [i for i, row in enumerate(rows) if not aliases.get(row["name"])]
    progress = True
    while progress:
        progress = False
        for i in list(todo):
            hit = single(rows[i]["name"])
            if hit:
                found[i] = [hit]
                taken.add(hit)
                todo.remove(i)
                progress = True
    for i in todo:
        name = rows[i]["name"]
        group = parts(name)
        if not group and re.search(r"\s(&|\+)\s", name):
            pieces = [single(p) for p in re.split(r"\s(?:&|\+)\s", name)]
            group = pieces if all(pieces) else []
        if group:
            found[i] = group
            taken.update(group)
        else:
            missing.append(name)
    return found, missing


# ---------------------------------------------------------------- difficulty

# The sheet's (Japanese-style) wording -> the grades of resorts that use colours.
_COLOURS = {
    "China": {"First timer": "Green", "Beginner": "Green", "Beginner/Intermediate": "Blue", "Intermediate": "Blue",
              "Intermediate/Advanced": "Black", "Advanced": "Black", "Expert": "Black"},
    "Europe": {"First timer": "Blue", "Beginner": "Blue", "Beginner/Intermediate": "Blue", "Intermediate": "Red",
               "Intermediate/Advanced": "Black", "Advanced": "Black", "Expert": "Black"},
    "North America": {"First timer": "Green circle", "Beginner": "Green circle", "Beginner/Intermediate": "Blue square",
                      "Intermediate": "Blue square", "Intermediate/Advanced": "Black diamond",
                      "Advanced": "Black diamond", "Expert": "Double black diamond"},
}


def sheet_level(text: str, country: str) -> str | None:
    lv = _sheet_level(text, country)
    if lv is None or country == "Japan" or lv in ("Terrain park",) or lv in GRADE_NAMES:
        return lv
    region = "China" if country == "China" else "North America" if country in ("USA", "Canada") else "Europe"
    return _COLOURS[region].get(lv, lv)


def _sheet_level(text: str, country: str) -> str | None:
    """The sheet's wording -> the levels the website knows ('Intermediate–Advanced' ->
    'Intermediate/Advanced', 'Elementary' -> 'Beginner', 'Super Expert' -> 'Expert')."""
    t = clean_text(text).lower().replace("elementary", "beginner").replace("first timer", "first timer")
    if not t or t in ("—", "-", "n/a", "not found"):
        return None
    if "terrain park" in t or "park" == t:
        return "Terrain park"
    if "double black" in t:
        return "Expert" if country == "Japan" else "Double black diamond" if country in ("USA", "Canada") else "Black"
    found = [lv for lv in LEVEL_ORDER if lv.lower() in t]
    if not found:
        lv = level_en(text)
        return None if lv == "N/A" else lv
    lo, hi = found[0], found[-1]
    if lo == hi:
        return lo
    pair = f"{lo}/{hi}"
    return pair if pair in ("Beginner/Intermediate", "Intermediate/Advanced") else hi


PARK_NAME = re.compile(r"snow ?park|terrain park|half ?pipe|^parks?\b|\bparks?$|スノーパーク|ハーフパイプ|地形公园|单板公园", re.I)


def park_level(name: str) -> str | None:
    """'Terrain park' for runs named as one ('SNOW PARK', 'HALF PIPE', '70 Snowpark')."""
    n = clean_text(name)
    return "Terrain park" if PARK_NAME.search(n) and not re.search(r"enjoy|kids|キッズ|sled|そり", n, re.I) else None


def infer_level(avg: float | None, mx: float | None, country: str) -> str | None:
    """An unofficial difficulty from steepness (%), by the country's usual grading:
        Japan / China   beginner up to ~15°, intermediate up to ~25°, advanced up to ~32°, expert beyond
                        (steepest part; Chinese resorts' green / blue / black)
        Europe          blue up to 25%, red up to 40%, black beyond (steepest part)
        North America   green up to 25%, blue up to 40%, black up to 60%, double black beyond
    Without a maximum, 1.5 x the average stands in for it."""
    steep = mx if mx is not None else (avg * 1.5 if avg is not None else None)
    if steep is None:
        return None
    deg = math.degrees(math.atan(steep / 100))
    if country == "Japan":
        return "Beginner" if deg <= 15 else "Intermediate" if deg <= 25 else "Advanced" if deg <= 32 else "Expert"
    if country == "China":
        return "Green" if deg <= 15 else "Blue" if deg <= 25 else "Black"
    if country in ("USA", "Canada"):
        return ("Green circle" if steep <= 25 else "Blue square" if steep <= 40
                else "Black diamond" if steep <= 60 else "Double black diamond")
    return "Blue" if steep <= 25 else "Red" if steep <= 40 else "Black"


# ---------------------------------------------------------------- per resort

def resort_runs(resort: dict) -> list[dict]:
    """The runs the scraper records (saved data, or a fresh scrape for a new resort)."""
    now = _read_json(DATA_DIR / "now" / f"{resort['id']}.json")
    runs = (now.get("live") or {}).get("runs") or (now.get("record") or {}).get("runs")
    if runs:
        return runs
    from scraper.run import scrape_resort
    return scrape_resort(resort).get("runs") or []


def manual_steepness() -> dict[str, dict]:
    """steepness.yaml (figures entered by hand): {resort id: {"source": ..., "runs": {name: {...}}}}."""
    if not MANUAL.exists():
        return {}
    return yaml.safe_load(MANUAL.read_text(encoding="utf-8")) or {}


def build(resort: dict, rows: list[dict], runs: list[dict], cfg: dict, manual: dict, estimates: dict,
          report: bool) -> dict:
    rid, country = resort["id"], resort.get("country") or "Japan"
    found, missing = match_rows(rows, runs, (cfg.get("aliases") or {}).get(rid) or {})
    by_name = {r["name"]: r for r in runs}
    out_runs: dict[str, dict] = {}
    groups = []
    for i, names in found.items():
        row = rows[i]
        info = {k: v for k, v in (("no", row["no"]), ("len", round(row["len"]) if row["len"] else None),
                                   ("avg", row["avg"]), ("max", row["max"])) if v is not None}
        if "avg" in info or "max" in info:
            info["steep_src"] = "sheet"
        lv = sheet_level(row["level"], country)
        if len(names) == 1:
            r = by_name[names[0]]
            if r.get("level") in (None, "", "N/A") and lv:
                info.update(level=lv, level_src="sheet")
            out_runs[names[0]] = info
        else:
            g = {"name": row["name"], **info, "members": names}
            own = [by_name[n].get("level") for n in names if by_name[n].get("level") not in (None, "", "N/A")]
            if lv and not own:
                g.update(level=lv, level_src="sheet")
            groups.append(g)
        if report:
            print(f"   {row['name']!r} -> {names}")
    # hand-entered figures (steepness.yaml) for runs the sheet doesn't cover
    from scraper.steepness import convert
    figures, unknown = convert(manual.get(rid) or {}, runs)
    for name in unknown:
        print(f"   steepness.yaml: no run called {name!r}")
    for target, v in figures.items():
        if target in by_name and not any(k in out_runs.get(target, {}) for k in ("avg", "max")):
            entry = out_runs.setdefault(target, {})
            for k in ("avg", "max", "len"):
                if v.get(k) is not None and k not in entry:
                    entry[k] = v[k]
            if "avg" in v or "max" in v:
                entry["steep_src"] = "resort"
    # estimates for runs still without steepness (not inside a group with figures)
    grouped = {n for g in groups for n in g["members"]}
    for r in runs:
        if r["name"] in grouped:
            continue
        entry = out_runs.get(r["name"], {})
        if "avg" not in entry and "max" not in entry and r["name"] in estimates:
            e = estimates[r["name"]]
            entry.update({k: e[k] for k in ("avg", "max") if e.get(k) is not None}, steep_src="estimate")
            out_runs[r["name"]] = entry
    # difficulty for runs still without one: inferred from their steepness
    for r in runs:
        if r["name"] in grouped or r.get("level") not in (None, "", "N/A"):
            continue
        entry = out_runs.get(r["name"], {})
        if entry.get("level"):
            continue
        lv = park_level(r["name"]) or park_level(r.get("name_en") or "")
        if lv:
            entry.update(level=lv, level_src="name")
            out_runs[r["name"]] = entry
            continue
        lv = infer_level(entry.get("avg"), entry.get("max"), country)
        if lv:
            entry.update(level=lv, level_src="inferred")
            out_runs[r["name"]] = entry
    for g in groups:
        if not g.get("level"):
            own = [by_name[n].get("level") for n in g["members"] if by_name[n].get("level") not in (None, "", "N/A")]
            if not own:
                lv = infer_level(g.get("avg"), g.get("max"), country)
                if lv:
                    g.update(level=lv, level_src="inferred")
    if missing:
        print(f"   not matched: {missing}")
    unused = [r["name_en"] for r in runs if r["name"] not in out_runs and r["name"] not in grouped]
    if rows and unused and report:
        print(f"   runs without a sheet row: {unused}")
    return {"runs": out_runs, "groups": groups, "missing": missing}


def write_levels() -> dict:
    """docs/data/run_levels.json: {resort id: {run name: [difficulty, "sheet" | "inferred"]}},
    the difficulties the resorts' status pages don't give, from every runs file (a grouped run's
    sections get the run's). The website only uses one where the status page gives none."""
    out = {}
    for path in sorted(OUT_DIR.glob("*.json")):
        runs = (_read_json(path) or {}).get("runs") or {}
        found = {name: [v["level"], v.get("level_src") or "sheet"] for name, v in runs.items() if v.get("level")}
        for g in (_read_json(path) or {}).get("groups") or []:   # a grouped run's sections: the run's own
            if g.get("level"):
                for m in g["members"]:
                    found.setdefault(m, [g["level"], g.get("level_src") or "sheet"])
        if found:
            out[path.stem] = found
    _write_json(LEVELS_FILE, out, compact=True)
    return out


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    if "--levels" in argv:
        n = sum(map(len, write_levels().values()))
        print(f"{LEVELS_FILE.relative_to(ROOT)}: {n} runs")
        return 0
    report = "--report" in argv
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    text = requests.get(cfg["sheet"], timeout=60).text
    rows = sheet_rows(text, cfg.get("sections") or {})
    manual = manual_steepness()
    resorts = [r for r in load_config() if r.get("enabled", True)]
    runs_of = {r["id"]: resort_runs(r) for r in resorts}
    assign_blocks(rows, runs_of, cfg.get("aliases") or {})
    use_estimates = "--no-estimates" not in argv
    problems = 0
    for resort in resorts:
        rid = resort["id"]
        runs = runs_of[rid]
        if not runs:
            continue
        estimates = {}
        first = None
        if use_estimates:
            with contextlib.redirect_stdout(io.StringIO()):   # a dry run: which runs still lack figures
                first = build(resort, rows.get(rid, []), runs, cfg, manual, {}, False)
        grouped = {n for g in (first or {}).get("groups", []) for n in g["members"]}
        lacking = first and any(not {"avg", "max"} & set(first["runs"].get(r["name"], {}))
                                for r in runs if r["name"] not in grouped)
        if lacking:   # only download map data when some run has no figures
            from scraper import steepness_estimate
            try:
                estimates = steepness_estimate.resort_steepness(resort, runs)
            except Exception as e:
                print(f"{rid}: steepness estimate failed ({type(e).__name__}: {e})")
        print(f"{rid}: {len(rows.get(rid, []))} sheet rows, {len(runs)} runs")
        result = build(resort, rows.get(rid, []), runs, cfg, manual, estimates, report)
        problems += len(result["missing"])
        sources = {}
        if rows.get(rid):
            sources["sheet"] = cfg.get("source", "spreadsheet")
        if (manual.get(rid) or {}).get("source"):
            sources["resort"] = manual[rid]["source"]
        if any(v.get("steep_src") == "estimate" for v in result["runs"].values()):
            sources["estimate"] = "estimated from OpenStreetMap run lines and terrain heights"
        _write_json(OUT_DIR / f"{rid}.json", {
            "sources": sources,
            "numbers": rid in (cfg.get("show_numbers") or []),
            "runs": result["runs"],
            "groups": result["groups"],
        }, compact=True)
    write_levels()
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
