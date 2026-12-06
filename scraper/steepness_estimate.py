"""Estimated run steepness, for runs no published figure covers (scraper/run_details.py
uses it; the website marks these figures "estimate").

    1. the run's line from OpenStreetMap (ways tagged piste:type=downhill near the resort, via
       the Overpass API), matched to the run's name; pieces of a run joined together, a
       same-named run at a neighbouring resort left out
    2. heights every 20 m along it from free terrain tiles (AWS Terrain Tiles, "Terrarium"
       PNGs at zoom 13), smoothed over 100 m
    average = drop / length (a run drawn only as an area: its highest to its lowest point)
    maximum = the steepest 100 m
Terrain models smooth the ground, so short steep pitches come out gentler than they are.
Downloads are cached in .cache/steepness/ (not committed).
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
from difflib import SequenceMatcher
from pathlib import Path

import requests

from scraper.run import ROOT
from scraper.common import clean_text

OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter", "https://maps.mail.ru/osm/tools/overpass/api/interpreter")
TILES = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
TILE_ZOOM = 13
HEADERS = {"User-Agent": "ski-status-steepness/1.0"}
CACHE = ROOT / ".cache" / "steepness"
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


_REF = re.compile(r"^([a-z]?\d+[a-z]?)\s")
# European slope colours and the OSM piste:difficulty values they go with
EU_DIFFICULTY = {"Green": {"novice", "easy"}, "Blue": {"novice", "easy"}, "Red": {"intermediate"}, "Black": {"advanced", "expert"}}


def ref_of(name: str) -> str | None:
    """The piste number a name starts with ('4b gletscherpiste 2' -> '4b'), or None."""
    m = _REF.match(norm(name) + " ")
    return m.group(1) if m else None


def way_refs(tags: dict) -> set[str]:
    """A way's piste numbers: its ref tag and the number its name starts with (they can differ
    when the map is tagged wrongly, so either counts)."""
    ref = tags.get("piste:ref") or tags.get("ref")
    return {r for r in (ref and (ref_of(ref) or norm(ref)), ref_of(tags.get("name") or "")) if r}


def _close(w: str, k: str) -> bool:
    """Is OSM key k close enough to the run's key w (similarity >= 0.88)?"""
    return len(w) >= 4 and len(k) >= 4 and SequenceMatcher(None, w, k).ratio() >= 0.88


def base_name(name: str) -> str:
    """The name without its piste number: '3a Plattenkar' -> 'plattenkar'."""
    n = norm(name)
    return re.sub(r"^[a-z]?\d+[a-z]?\s+", "", n) or n


def match(run: dict, index: dict[str, list[int]], ways: list[dict] | None = None,
          grades: dict[str, set[str]] | None = None, shared: set[str] | None = None) -> list[int]:
    """OSM way numbers for a run: exact key match first, else a close one (see _close).
    A way with a different piste number from the run's ('2' / '4a') is never its line; for a
    close match the difficulty must agree too, where `grades` says how (Gletscherseepiste, a
    black run, is not the intermediate Gletscherpiste). Runs told apart only by their number
    (`shared` base names: Obertauern's 3a-3g Plattenkar, named after the lift) need a way with
    that number: a way just named "Plattenkar" could be any of them. Runs named only by
    their number take the ways with that number."""
    wanted = keys(run["name"]) | keys(run.get("name_en") or "")
    ref = ref_of(run["name"]) or ref_of(run.get("name_en") or "")
    fits_grade = (grades or {}).get(run.get("level"))

    must_have_ref = bool(ref and shared and base_name(run["name"]) in shared)

    def same_piste(i: int) -> bool:
        refs = way_refs((ways[i].get("tags") or {})) if ways else set()
        if must_have_ref:
            return ref in refs
        return not (ref and refs and ref not in refs)

    def same_grade(i: int) -> bool:
        difficulty = ((ways[i].get("tags") or {}).get("piste:difficulty")) if ways else None
        return not (fits_grade and difficulty and difficulty not in fits_grade)

    hit = [i for k in wanted for i in index.get(k, []) if same_piste(i)]
    if hit:
        return sorted(set(hit))
    if ref and base_name(run["name"]) in (ref, "ski route"):
        # Named only by its number (the Skicircus: "10", "103d (ski route)"): the ways with
        # that piste number (index key "#10"), if the difficulty agrees.
        return sorted({i for i in index.get("#" + ref, []) if same_grade(i)})
    best, score = [], 0.0
    for k in index:
        for w in wanted:
            if _close(w, k):
                s = SequenceMatcher(None, w, k).ratio()
                ok = [i for i in index[k] if same_piste(i) and same_grade(i)]
                if s > score and ok:
                    best, score = ok, s
    return sorted(set(best))


# ---------------------------------------------------------------- per resort

def resort_steepness(resort: dict, runs: list[dict]) -> dict[str, dict]:
    """{run name: {"avg": %, "max": %}} for the runs found on OpenStreetMap."""
    if not runs or not resort.get("location"):
        return {}
    opts = resort.get("steepness") or {}
    lat, lon = opts.get("lat", resort["location"]["lat"]), opts.get("lon", resort["location"]["lon"])
    ways = osm_pistes(lat, lon, opts.get("radius_km", DEFAULT_RADIUS_KM))
    index: dict[str, list[int]] = {}
    for i, w in enumerate(ways):
        for n in osm_names(w.get("tags") or {}):
            for k in keys(n):
                index.setdefault(k, []).append(i)
        for r in way_refs(w.get("tags") or {}):
            index.setdefault("#" + r, []).append(i)

    grades = EU_DIFFICULTY if resort.get("group") == "europe" else None
    bases = [base_name(r["name"]) for r in runs if ref_of(r["name"])]
    shared = {b for b in bases if bases.count(b) > 1}
    matched = {r["name"]: connected(match(r, index, ways, grades, shared), ways, (lat, lon)) for r in runs}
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

    out = {}
    for r in runs:
        parts = [measured[i] for i in matched[r["name"]] if i in measured]
        lines = [p for p in parts if not p[3]]
        parts = lines or parts   # a run drawn both as a line and as an area: the line is its route
        if parts:
            drop, length = sum(p[0] for p in parts), sum(p[1] for p in parts)
            avg = round(100 * drop / length)
            out[r["name"]] = {"avg": avg, "max": max(round(max(p[2] for p in parts)), avg)}
    return out
