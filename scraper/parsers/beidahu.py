"""Beidahu (Jilin, China) — https://www.beidahu.com/ (Chinese; the English site has the same).

The homepage has a "雪道开放情况" (Snow Slope Opening Status) block that lists only what is
OPEN: the open cableways (索道) with their hours, and the open runs under level headings.
The resort fills it in by hand, and it has no date of its own (the date shown above it is
just today's, printed by the browser), so it can lag behind.

The full lists of runs (with levels) and cableways come from the Snow page (data_url:
/about/6.html); everything starts closed, and apply_status() marks the ones in the
homepage's open block (status_url) as open. Names are Chinese on the pages; the English
names are the resort's own, from the English Snow page (same order). Magic carpets in the
open block are not counted (they aren't in the lift list).
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from scraper.common import clean_hours, clean_text, lift, run

NAMES_EN = {
    "阳光大道": "Sunshine Avenue", "凌云大道": "Lingyun Avenue", "H10追风大道": "H10 Chifeng Avenue",
    "星光大道": "Avenue of Stars", "H5": "H5", "H6岗梁道": "H6 Gangliang Road", "H7": "H7", "H11": "H11",
    "H12": "H12", "H13": "H13", "H15": "H15", "H16慕雪道": "H16 Mu Xue Road", "H18南楼大道": "H18 Nanlou Avenue",
    "D3": "D3", "D4": "D4", "D5昆仑大道": "D5 Kunlun Avenue", "林海雪原": "Linhai Xueyuan", "D8": "D8",
    "D9": "D9", "D10": "D10", "D11": "D11", "D12": "D12", "D13闪电道": "D13 Lightning Channel",
    "D14青云大道": "D14 Qingyun Avenue", "D15逍遥大道": "D15 Xiaoyao Avenue", "挑战者之路": "The Challenger's Road",
    "D16": "D16", "D17": "D17", "D18": "D18", "D19": "D19", "D20": "D20", "D21": "D21", "D22": "D22",
    "蘑菇道": "Mushroom Road",
    "B索": "B cable", "C索": "C cable", "D索": "D cable", "E索": "E cable", "UU索": "UU cable",
    "5索": "5 cable", "G索": "G cable", "H索": "H cable", "K索": "K cable", "J索": "J cable",
}

# Level wording on the Snow page -> grade (Chinese resorts: green / blue / black). Two-level
# runs count under the harder one, as for Japan.
GRADE = {"初级道": "Green", "初中级道": "Blue", "中级道": "Blue", "中高级道": "Black", "高级道": "Black"}


def _tables(html: str):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for table in soup.select("table"):
        rows = [[clean_text(td.get_text(" ")) for td in tr.find_all("td")] for tr in table.select("tr")]
        out.append([r for r in rows if r and r[0]])
    return out


def parse(html: str, options: dict) -> dict:
    """The Snow page: every run (with its level) and every cableway, all closed for now."""
    runs, lifts = [], []
    for rows in _tables(html):
        head = rows[0] if rows else []
        if head and head[0] == "雪道":          # runs: 雪道 | 长度 | 落差 | 平均宽度 | 平均坡度 | 级别 | 备注
            for r in rows[1:]:
                level = r[5] if len(r) > 5 else ""
                runs.append(run(r[0], "未开放", name_en=NAMES_EN.get(r[0]), status="closed", grade=GRADE.get(level)))
        elif head and head[0] == "索道名称":    # cableways: 名称 | 长度 | 高差
            for r in rows[1:]:
                lifts.append(lift(r[0], "未开放", name_en=NAMES_EN.get(r[0]), status="closed"))
    return {"source_updated": None, "snow_depth_cm": None, "new_snow_cm": None, "lifts": lifts, "runs": runs}


def open_block(html: str) -> tuple[dict[str, str], set[str]]:
    """The homepage's open block -> ({open cableway: hours}, {open run names})."""
    soup = BeautifulSoup(html, "html.parser")
    title = next((p for p in soup.find_all("p") if clean_text(p.get_text()) == "开放索道"), None)
    if title is None:
        raise ValueError("open lifts block (开放索道) not found on the homepage")
    box = title.find_parent(class_=re.compile(r"e_container-18\b")) or title.find_parent("div").find_parent("div").find_parent("div")
    lifts, runs = {}, set()
    last_lift, carpets = None, False
    for p in box.find_all("p"):
        text = clean_text(p.get_text())
        if not text or text in ("开放索道", "开放雪道") or "滑雪度假区" in text:
            continue
        if text.endswith("索"):                       # a cableway, then its hours
            last_lift = text
            lifts[text] = ""
        elif re.match(r"^\d{1,2}:\d{2}", text):
            if last_lift:
                lifts[last_lift] = text
        elif text in GRADE or text == "连接道":       # a level heading: the runs follow
            carpets = False
        elif text == "魔毯":                          # magic carpets (not in the lift list)
            carpets = True
        elif not carpets:
            runs.update(n for n in re.split(r"[，,、]\s*", text) if n)
    return lifts, runs


def apply_status(parsed: dict, html: str, options: dict) -> None:
    """Mark the cableways and runs in the homepage's open block as open."""
    open_lifts, open_runs = open_block(html)
    for l in parsed["lifts"]:
        if l["name"] in open_lifts:
            l.update(status="open", raw="开放", hours=clean_hours(open_lifts[l["name"]]))
    for r in parsed["runs"]:
        if r["name"] in open_runs:
            r.update(status="open", raw="开放")
