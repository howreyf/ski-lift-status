"""Average and maximum steepness of each run, for the website's run lists.

Few resorts publish steepness per run, so it is estimated from public map data:
    1. the run's line from OpenStreetMap (ways tagged piste:type=downhill near the resort,
       via the Overpass API), matched to the run names the scraper records
    2. heights every 20 m along that line from free terrain tiles (AWS Terrain Tiles,
       "Terrarium" PNGs at zoom 13, roughly 15-20 m per pixel; built from SRTM, national
       elevation models and others), read straight from the images (no request limits)
    average steepness = the run's drop / its length (for a run drawn as several pieces:
                        their drops / their lengths added up; for a run drawn only as an area:
                        its highest to its lowest point, in a straight line)
    maximum steepness = the steepest 100 m stretch
Both in percent (100% = 45°). Terrain models smooth the ground, and heights are averaged over
100 m, so short steep pitches come out gentler than they are: the maximum is a lower bound,
roughly. Where a resort publishes a
figure itself it's used instead (source "resort"): Beidahu's average slope.

Run occasionally, not on every scrape (runs don't change often):
    python -m scraper.steepness                 # every resort
    python -m scraper.steepness big-sky zao-onsen
Writes docs/data/runs/<resort id>.json: {"runs": {run name: {"avg": 18, "max": 35, "src": "estimate"}},
"source": ..., "updated": ...}. Downloads are cached in .cache/steepness/ (not committed),
so a re-run only downloads what's missing.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import sys
import time
import unicodedata
import zlib
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

import requests

from scraper.run import DATA_DIR, ROOT, _read_json, _write_json, load_config
from scraper.common import clean_text

OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter")
TILES = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
TILE_ZOOM = 13
HEADERS = {"User-Agent": "ski-status-steepness/1.0"}
CACHE = ROOT / ".cache" / "steepness"
OUT_DIR = DATA_DIR / "runs"
STEP_M = 20          # sample the line every 20 m
WINDOW_M = 100       # maximum = steepest 100 m stretch
DEFAULT_RADIUS_KM = 4


# ---------------------------------------------------------------- downloads (cached)

def _cached(key: str, fetch) -> dict | list:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{hashlib.sha1(key.encode()).hexdigest()}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    data = fetch()
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def osm_pistes(lat: float, lon: float, radius_km: float) -> list[dict]:
    """Downhill pistes (ways with their node coordinates and tags) within the radius."""
    q = (f'[out:json][timeout:120];way["piste:type"="downhill"](around:{int(radius_km * 1000)},{lat},{lon});'
         f'out tags geom;')

    def fetch():
        last = None
        for attempt in range(3):
            for url in OVERPASS:
                try:
                    r = requests.post(url, data={"data": q}, headers=HEADERS, timeout=150)
                    if r.ok:
                        return r.json()["elements"]
                    last = f"HTTP {r.status_code}"
                except requests.RequestException as e:
                    last = type(e).__name__
            time.sleep(10 * (attempt + 1))
        raise RuntimeError(f"Overpass failed ({last})")

    return _cached(q, fetch)


def _png_rows(data: bytes) -> tuple[int, int, list[bytes]]:
    """Decode an 8-bit RGB / RGBA PNG (no interlacing) -> (width, bytes per pixel, rows)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, width = 8, b"", 0
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
            if depth != 8 or colour not in (2, 6):
                raise ValueError("unsupported PNG")
            bpp = 3 if colour == 2 else 4
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw, stride, rows, prev = zlib.decompress(idat), width * bpp, [], bytearray(width * bpp)
    for y in range(height):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            left = line[i - bpp] if i >= bpp else 0
            up, ul = prev[i], prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + left) & 255
            elif f == 2:
                line[i] = (line[i] + up) & 255
            elif f == 3:
                line[i] = (line[i] + (left + up) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(up - ul), abs(left - ul), abs(left + up - 2 * ul)
                line[i] = (line[i] + (left if pa <= pb and pa <= pc else up if pb <= pc else ul)) & 255
        rows.append(bytes(line))
        prev = line
    return width, bpp, rows


_tiles: dict[tuple[int, int], list[list[float]]] = {}


def _tile(x: int, y: int) -> list[list[float]]:
    """Heights (m) of one terrain tile, 256 x 256 (Terrarium: R*256 + G + B/256 - 32768)."""
    if (x, y) not in _tiles:
        CACHE.mkdir(parents=True, exist_ok=True)
        path = CACHE / f"terrarium-{TILE_ZOOM}-{x}-{y}.png"
        if not path.exists():
            r = requests.get(TILES.format(z=TILE_ZOOM, x=x, y=y), headers=HEADERS, timeout=60)
            r.raise_for_status()
            path.write_bytes(r.content)
        width, bpp, rows = _png_rows(path.read_bytes())
        _tiles[(x, y)] = [[row[i * bpp] * 256 + row[i * bpp + 1] + row[i * bpp + 2] / 256 - 32768
                           for i in range(width)] for row in rows]
    return _tiles[(x, y)]


def _pixel(gx: int, gy: int) -> float:
    return _tile(gx // 256, gy // 256)[gy % 256][gx % 256]


def elevations(points: list[tuple[float, float]]) -> list[float | None]:
    """Heights (m) of many points, read from the terrain tiles (bilinear between pixels)."""
    n = 2 ** TILE_ZOOM
    out = []
    for lat, lon in points:
        fx = (lon + 180) / 360 * n * 256 - 0.5
        s = math.sin(math.radians(lat))
        fy = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n * 256 - 0.5
        x0, y0 = int(math.floor(fx)), int(math.floor(fy))
        tx, ty = fx - x0, fy - y0
        h = (_pixel(x0, y0) * (1 - tx) * (1 - ty) + _pixel(x0 + 1, y0) * tx * (1 - ty)
             + _pixel(x0, y0 + 1) * (1 - tx) * ty + _pixel(x0 + 1, y0 + 1) * tx * ty)
        out.append(h)
    return out


# ---------------------------------------------------------------- geometry

def _dist(a, b) -> float:
    """Metres between two (lat, lon) points (equirectangular is plenty for short steps)."""
    k = math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot((b[0] - a[0]) * 111_320, (b[1] - a[1]) * 111_320 * k)


def resample(line: list[tuple[float, float]], step: float = STEP_M) -> list[tuple[float, float]]:
    """Points every `step` metres along the line (and its end)."""
    out, carry = [line[0]], 0.0
    for a, b in zip(line, line[1:]):
        d = _dist(a, b)
        pos = step - carry
        while pos <= d:
            t = pos / d
            out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
            pos += step
        carry = (carry + d) % step
    if _dist(out[-1], line[-1]) > step / 4:
        out.append(line[-1])
    return out


def way_profile(way: dict) -> tuple[float, float, float] | None:
    """(points every STEP_M metres, length m) of one OSM way, or None if too short."""
    line = [(n["lat"], n["lon"]) for n in way.get("geometry") or []]
    if len(line) < 2:
        return None
    pts = resample(line)
    length = sum(_dist(a, b) for a, b in zip(pts, pts[1:]))
    if length < 60:
        return None
    return pts, length


def smooth(heights: list[float], k: int) -> list[float]:
    """Moving average over k points. The terrain model's heights come in 90 m squares, so a
    line crossing from one square to the next jumps; averaging removes those false steps."""
    if len(heights) <= k:
        return heights
    half = k // 2
    return [sum(heights[max(0, i - half):i + half + 1]) / len(heights[max(0, i - half):i + half + 1])
            for i in range(len(heights))]


def steepness(heights: list[float], length: float) -> tuple[float, float]:
    """(drop m, steepest WINDOW_M stretch in %) from heights every STEP_M metres."""
    drop = abs(heights[0] - heights[-1])
    k = max(1, round(WINDOW_M / STEP_M))
    heights = smooth(heights, k + 1)
    steepest = 0.0
    if len(heights) > k:
        steepest = max(abs(heights[i + k] - heights[i]) / (k * STEP_M) for i in range(len(heights) - k))
    else:
        steepest = drop / length
    return drop, steepest * 100


# ---------------------------------------------------------------- matching run names

_DROP_WORDS = re.compile(r"\b(course|run|piste|trail|slope|road|avenue|track|pista|abfahrt|コース|ゲレンデ)\b", re.I)


def norm(name: str) -> str:
    """'Family Course' / 'ファミリーコース' / '10 Alpe Giomein 2' -> comparable keys."""
    s = unicodedata.normalize("NFKC", clean_text(name)).lower()
    s = s.replace("コース", " ").replace("’", "'")
    s = _DROP_WORDS.sub(" ", s)
    s = re.sub(r"[()\[\]{}・,.'\"\-–_/#:]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def keys(name: str) -> set[str]:
    """The name, and without a leading piste number ('10 alpe giomein 2' -> 'alpe giomein 2')."""
    n = norm(name)
    out = {n, n.replace(" ", "")}
    stripped = re.sub(r"^\d+[a-z]?\s+", "", n)
    if stripped and stripped != n:
        out |= {stripped, stripped.replace(" ", "")}
    return {k for k in out if k}


def osm_names(tags: dict) -> list[str]:
    names = [tags.get(k) for k in ("name", "name:en", "name:ja", "name:zh", "name:it", "name:de", "piste:name", "official_name")]
    ref = tags.get("piste:ref") or tags.get("ref")
    if ref and tags.get("name"):
        names.append(f"{ref} {tags['name']}")
    return [n for n in names if n]


def connected(idxs: list[int], ways: list[dict], centre: tuple[float, float]) -> list[int]:
    """Of the ways matched to a run, those joined to the one nearest the resort (pieces of one
    run share their ends). Another resort's run with the same name nearby is left out."""
    if len(idxs) <= 1:
        return idxs
    nodes = {i: [(n["lat"], n["lon"]) for n in ways[i].get("geometry") or []] for i in idxs}
    nodes = {i: pts for i, pts in nodes.items() if pts}
    if not nodes:
        return []
    near = lambda i: min(_dist(p, centre) for p in nodes[i])
    group = [min(nodes, key=near)]
    rest = [i for i in nodes if i != group[0]]
    grew = True
    while grew and rest:
        grew = False
        for i in list(rest):
            ends = (nodes[i][0], nodes[i][-1])
            if any(_dist(e, p) < 40 for g in group for p in nodes[g] for e in ends) or                any(_dist(e, p) < 40 for g in group for e in (nodes[g][0], nodes[g][-1]) for p in nodes[i]):
                group.append(i)
                rest.remove(i)
                grew = True
    return sorted(group)


def match(run: dict, index: dict[str, list[int]]) -> list[int]:
    """OSM way numbers for a run: exact key match first, else a close one (similarity >= 0.88)."""
    wanted = keys(run["name"]) | keys(run.get("name_en") or "")
    hit = [i for k in wanted for i in index.get(k, [])]
    if hit:
        return sorted(set(hit))
    best, score = None, 0.0
    for k in index:
        for w in wanted:
            if len(w) >= 4 and len(k) >= 4:
                s = SequenceMatcher(None, w, k).ratio()
                if s > score:
                    best, score = k, s
    return index[best] if best and score >= 0.88 else []


# ---------------------------------------------------------------- per resort

def official(resort: dict) -> dict[str, float]:
    """Average steepness (%) a resort publishes itself, by run name."""
    if resort["parser"] == "beidahu":
        from bs4 import BeautifulSoup
        from scraper.common import fetch
        soup = BeautifulSoup(fetch(resort["data_url"]), "html.parser")
        out = {}
        for tr in soup.select("table tr"):
            tds = [clean_text(td.get_text()) for td in tr.find_all("td")]
            if len(tds) >= 5 and tds[4].endswith("%"):
                out[tds[0]] = float(tds[4].rstrip("%"))
        return out
    return {}


def latest_runs(rid: str, group_file: str) -> list[dict]:
    """The run names recorded for the resort (from its live file, else its newest record)."""
    now = _read_json(DATA_DIR / "now" / f"{rid}.json")
    runs = (now.get("live") or {}).get("runs") or (now.get("record") or {}).get("runs") or []
    return [{"name": r["name"], "name_en": r.get("name_en")} for r in runs]


def resort_steepness(resort: dict) -> dict:
    runs = latest_runs(resort["id"], "")
    if not runs:
        return {}
    opts = resort.get("steepness") or {}
    lat, lon = opts.get("lat", resort["location"]["lat"]), opts.get("lon", resort["location"]["lon"])
    ways = osm_pistes(lat, lon, opts.get("radius_km", DEFAULT_RADIUS_KM))
    index: dict[str, list[int]] = {}
    for i, w in enumerate(ways):
        for n in osm_names(w.get("tags") or {}):
            for k in keys(n):
                index.setdefault(k, []).append(i)

    matched = {r["name"]: connected(match(r, index), ways, (lat, lon)) for r in runs}
    profiles: dict[int, tuple] = {}
    for idxs in matched.values():
        for i in idxs:
            if i not in profiles:
                profiles[i] = way_profile(ways[i])
    # heights for every sampled point of every matched way, in one go
    order = [i for i, p in profiles.items() if p]
    heights = elevations([pt for i in order for pt in profiles[i][0]])
    pos = 0
    measured = {}
    for i in order:
        pts, length = profiles[i]
        h = heights[pos:pos + len(pts)]
        pos += len(pts)
        if None in h:
            continue
        drop, steepest = steepness(h, length)
        closed = _dist(pts[0], pts[-1]) < 1
        if closed:
            # The run is drawn as an area (its outline): the start and end are the same point.
            # Average = from its highest to its lowest point, in a straight line (the fall line).
            hi, lo = max(range(len(h)), key=h.__getitem__), min(range(len(h)), key=h.__getitem__)
            drop, length = h[hi] - h[lo], max(_dist(pts[hi], pts[lo]), 30.0)
        measured[i] = (drop, length, steepest, closed)

    own = official(resort)
    out = {}
    for r in runs:
        parts = [measured[i] for i in matched[r["name"]] if i in measured]
        lines = [p for p in parts if not p[3]]
        parts = lines or parts   # a run drawn both as a line and as an area: the line is its route
        entry = {}
        if parts:
            drop, length = sum(p[0] for p in parts), sum(p[1] for p in parts)
            entry = {"avg": round(100 * drop / length), "max": round(max(p[2] for p in parts)), "src": "estimate"}
            entry["max"] = max(entry["max"], entry["avg"])
        if r["name"] in own:
            entry["avg"], entry["src"] = round(own[r["name"]]), "resort" if not parts else "resort+estimate"
            if "max" in entry:
                entry["max"] = max(entry["max"], entry["avg"])
        if entry:
            out[r["name"]] = entry
    return out


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    resorts = [r for r in load_config() if r.get("enabled", True) and (not argv or r["id"] in argv)]
    for r in resorts:
        try:
            runs = resort_steepness(r)
        except Exception as e:
            print(f"{r['id']}: FAILED ({type(e).__name__}: {e})")
            continue
        total = len(latest_runs(r["id"], ""))
        if not total:
            print(f"{r['id']}: no runs published")
            continue
        _write_json(OUT_DIR / f"{r['id']}.json", {
            "updated": date.today().isoformat(),
            "source": "estimate: OpenStreetMap run lines + AWS Terrain Tiles heights; "
                      "resort: the resort's own figure",
            "runs": runs,
        }, compact=True)
        print(f"{r['id']}: steepness for {len(runs)} of {total} runs")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
