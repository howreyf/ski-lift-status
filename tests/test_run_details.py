"""scraper/run_details.py: the run details spreadsheet (numbers, difficulty, length, steepness)."""

import unittest

import json
import tempfile
from pathlib import Path
from unittest import mock

from scraper import run_details
from scraper.run_details import build, infer_level, match_rows, park_level, sheet_level, sheet_rows

SHEET = """Grand Hirafu,,,,,,,
No.,Run,Difficulty,Length,Avg %,Max %,Avg °,Max °
1,Family Course,Elementary,"1,200 m",12,20,,
2,Bambi,Intermediate–Advanced,900m,,,15,28
3,Typo Run,Advanced,500,40,30,,
Rusutsu,,,,,,,
1,Bambi,Intermediate,1.2 km,20,35,,
"""

RUNS = [
    {"name": "Bambi - Upper Zone", "name_en": "Bambi - Upper Zone", "status": "open", "level": "N/A"},
    {"name": "Bambi - Lower Zone", "name_en": "Bambi - Lower Zone", "status": "closed", "level": "N/A"},
    {"name": "ファミリーコース", "name_en": "Family Course", "status": "open", "level": "N/A"},
    {"name": "Steep One", "name_en": "Steep One", "status": "open", "level": "Advanced"},
    {"name": "Unknown One", "name_en": "Unknown One", "status": "open", "level": "N/A"},
    {"name": "SNOW PARK", "name_en": "SNOW PARK", "status": "open", "level": "N/A"},
]


class TestRunDetails(unittest.TestCase):
    def test_sheet_rows(self):
        rows = sheet_rows(SHEET, {"grand hirafu": "niseko-hirafu", "rusutsu": "rusutsu"})
        self.assertEqual([r["name"] for r in rows["niseko-hirafu"]], ["Family Course", "Bambi", "Typo Run"])
        fam, bambi, typo = rows["niseko-hirafu"]
        self.assertEqual((fam["no"], fam["len"], fam["avg"], fam["max"]), (1, 1200, 12, 20))
        self.assertEqual((bambi["avg"], bambi["max"]), (26.8, 53.2))   # degrees -> %
        self.assertIsNone(typo["avg"])                                  # max < avg: the average is a typo
        self.assertEqual(rows["rusutsu"][0]["len"], 1200)               # 1.2 km

    def test_block_under_no_heading(self):
        from scraper.run_details import assign_blocks
        text = SHEET + """,,,,,,,
#,Name,Difficulty,Length,Avg %,Max %,Avg °,Max °
5A,Steep One,—,—,30,40,,
–,Unknown One,—,—,,,,
"""
        rows = sheet_rows(text, {"grand hirafu": "x"})
        self.assertEqual([r["no"] for r in rows["?1"]], ["5A", None])     # numbers like 5A, or none
        assign_blocks(rows, {"x": [], "y": RUNS}, {})
        self.assertNotIn("?1", rows)
        self.assertEqual([r["name"] for r in rows["y"]], ["Steep One", "Unknown One"])

    def test_colour_grades(self):
        self.assertEqual(sheet_level("Advanced (double black)", "China"), "Black")
        self.assertEqual(sheet_level("Intermediate", "Italy"), "Red")
        self.assertEqual(sheet_level("Elementary", "USA"), "Green circle")

    def test_matching_and_groups(self):
        rows = [{"name": "Family Course"}, {"name": "Bambi"}, {"name": "Nowhere"}]
        found, missing = match_rows(rows, RUNS, {})
        self.assertEqual(found[0], ["ファミリーコース"])                 # by the English name
        self.assertEqual(sorted(found[1]), ["Bambi - Lower Zone", "Bambi - Upper Zone"])  # one run, two sections
        self.assertEqual(missing, ["Nowhere"])
        found, _ = match_rows([{"name": "Fam & Steep"}], RUNS, {"Fam & Steep": ["Family Course", "Steep One"]})
        self.assertEqual(found[0], ["ファミリーコース", "Steep One"])     # alias to several runs

    def test_sheet_level(self):
        self.assertEqual(sheet_level("Elementary", "Japan"), "Beginner")
        self.assertEqual(sheet_level("Intermediate–Advanced", "Japan"), "Intermediate/Advanced")
        self.assertEqual(sheet_level("Double Black", "Japan"), "Expert")
        self.assertEqual(sheet_level("Double Black", "USA"), "Double black diamond")
        self.assertIsNone(sheet_level("—", "Japan"))

    def test_infer_level(self):
        self.assertEqual(infer_level(10, 20, "Japan"), "Beginner")        # 20% = 11°
        self.assertEqual(infer_level(20, 40, "Japan"), "Intermediate")    # 22°
        self.assertEqual(infer_level(30, 60, "Japan"), "Advanced")        # 31°
        self.assertEqual(infer_level(40, 80, "Japan"), "Expert")          # 39°
        self.assertEqual(infer_level(20, None, "Japan"), "Intermediate")  # no max: 1.5 x average = 30% = 17°
        self.assertEqual(infer_level(10, 30, "Italy"), "Red")
        self.assertEqual(infer_level(10, 70, "USA"), "Double black diamond")
        self.assertEqual(infer_level(10, 30, "China"), "Blue")
        self.assertIsNone(infer_level(None, None, "Japan"))

    def test_build_fills_only_what_is_missing(self):
        rows = sheet_rows(SHEET, {"grand hirafu": "x", "rusutsu": "y"})["x"]
        rows[2]["name"] = "Steep One"
        out = build({"id": "x", "country": "Japan"}, rows, RUNS, {}, {},
                    {"Unknown One": {"avg": 30, "max": 60}, "Family Course": {"avg": 1, "max": 2}}, False)
        runs, groups = out["runs"], out["groups"]
        fam = runs["ファミリーコース"]
        self.assertEqual((fam["no"], fam["avg"], fam["steep_src"]), (1, 12, "sheet"))   # sheet beats an estimate
        self.assertEqual((fam["level"], fam["level_src"]), ("Beginner", "sheet"))        # resort gives none
        self.assertNotIn("level", runs["Steep One"])                                     # resort's own level kept
        self.assertEqual(runs["Unknown One"]["steep_src"], "estimate")
        self.assertEqual((runs["Unknown One"]["level"], runs["Unknown One"]["level_src"]), ("Advanced", "inferred"))
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0]["name"], groups[0]["level"]), ("Bambi", "Intermediate/Advanced"))
        self.assertEqual(sorted(groups[0]["members"]), ["Bambi - Lower Zone", "Bambi - Upper Zone"])

        self.assertEqual(out["runs"]["SNOW PARK"]["level"], "Terrain park")              # named as a park
        self.assertEqual(out["runs"]["SNOW PARK"]["level_src"], "name")

    def test_park_level(self):
        for name in ("SNOW PARK", "HALF PIPE", "70 Snowpark", "HAPPO PARKS", "Park", "スノーパーク"):
            self.assertEqual(park_level(name), "Terrain park", name)
        for name in ("Snow Enjoyment Park", "Parkway", "Panorama Course", "Kids Park"):
            self.assertIsNone(park_level(name), name)

    def test_write_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "runs"
            out_dir.mkdir()
            (out_dir / "x.json").write_text(json.dumps({"runs": {
                "A": {"level": "Beginner", "level_src": "sheet"}, "B": {"avg": 10},
                "C": {"level": "Black", "level_src": "inferred"}},
                "groups": [{"name": "G", "level": "Advanced", "level_src": "sheet", "members": ["G1", "G2", "A"]}]}),
                encoding="utf-8")
            (out_dir / "y.json").write_text(json.dumps({"runs": {"B": {"avg": 10}}, "groups": []}), encoding="utf-8")
            with mock.patch.object(run_details, "OUT_DIR", out_dir), \
                    mock.patch.object(run_details, "LEVELS_FILE", Path(tmp) / "run_levels.json"):
                levels = run_details.write_levels()
            self.assertEqual(levels, {"x": {"A": ["Beginner", "sheet"], "C": ["Black", "inferred"],
                                            "G1": ["Advanced", "sheet"], "G2": ["Advanced", "sheet"]}})
            self.assertEqual(json.loads((Path(tmp) / "run_levels.json").read_text(encoding="utf-8")), levels)


if __name__ == "__main__":
    unittest.main()


class TestSteepnessMatch(unittest.TestCase):
    """scraper/steepness_estimate.match: which OpenStreetMap lines are a run's."""

    WAYS = [
        {"tags": {"name": "Gletscherpiste", "ref": "4a", "piste:difficulty": "intermediate"}},
        {"tags": {"name": "Gletscherpiste", "piste:difficulty": "intermediate"}},
        {"tags": {"name": "10a Rettenwandpiste 2", "ref": "X4", "piste:difficulty": "intermediate"}},  # ref tagged wrongly
        {"tags": {"name": "Spitzbühl 4", "ref": "4", "piste:difficulty": "easy"}},
        {"tags": {"name": "Glestscherpiste", "piste:difficulty": "intermediate"}},
    ]

    def setUp(self):
        from scraper.steepness_estimate import keys, osm_names
        self.index = {}
        for i, w in enumerate(self.WAYS):
            for n in osm_names(w["tags"]):
                for k in keys(n):
                    self.index.setdefault(k, []).append(i)

    def match(self, name, level=None):
        from scraper.steepness_estimate import EU_DIFFICULTY, match
        return match({"name": name, "level": level}, self.index, self.WAYS, EU_DIFFICULTY)

    def test_piste_numbers_must_agree(self):
        self.assertEqual(self.match("4a Gletscherpiste 1", "Red"), [0])            # its numbered line
        self.assertEqual(self.match("4b Gletscherpiste 2", "Red"), [1])         # not 4a's line
        self.assertEqual(self.match("10a Rettenwandpiste 2", "Red"), [2])      # the name's number counts
        self.assertEqual(self.match("10 Rettenwandpiste 1", "Blue"), [])

    def test_close_names_need_the_same_difficulty(self):
        self.assertEqual(self.match("2 Gletscherseepiste", "Black"), [])        # not the intermediate Gletscherpiste
        self.assertEqual(self.match("Spitzbühl 1", "Red"), [])                 # Spitzbühl 4 is an easy run
        self.assertEqual(self.match("Spitzbühl 1", "Blue"), [3])
        self.assertEqual(self.match("Spitzbühl 1"), [3])                       # no colour: name only

    def test_runs_told_apart_by_number_need_a_numbered_line(self):
        from scraper.steepness_estimate import EU_DIFFICULTY, keys, match, osm_names
        ways = [{"tags": {"name": "Plattenkar", "piste:difficulty": "easy"}},
                {"tags": {"name": "Plattenkar", "piste:ref": "3b", "piste:difficulty": "easy"}}]
        index = {}
        for i, w in enumerate(ways):
            for n in osm_names(w["tags"]):
                for k in keys(n):
                    index.setdefault(k, []).append(i)
        shared = {"plattenkar"}   # 3a and 3b Plattenkar, both named after the lift
        self.assertEqual(match({"name": "3a Plattenkar", "level": "Red"}, index, ways, EU_DIFFICULTY, shared), [])
        self.assertEqual(match({"name": "3b Plattenkar", "level": "Blue"}, index, ways, EU_DIFFICULTY, shared), [1])
        self.assertEqual(match({"name": "3a Plattenkar", "level": "Red"}, index, ways, EU_DIFFICULTY), [0])  # a unique name: the unnumbered line

    def test_runs_named_only_by_number_take_lines_with_that_number(self):
        from scraper.steepness_estimate import EU_DIFFICULTY, keys, match, osm_names, way_refs
        ways = [{"tags": {"name": "Flutlicht", "piste:ref": "10", "piste:difficulty": "easy"}},
                {"tags": {"piste:ref": "103d", "piste:difficulty": "freeride"}},
                {"tags": {"piste:ref": "10", "piste:difficulty": "advanced"}}]
        index = {}
        for i, w in enumerate(ways):
            for n in osm_names(w["tags"]):
                for k in keys(n):
                    index.setdefault(k, []).append(i)
            for r in way_refs(w["tags"]):
                index.setdefault("#" + r, []).append(i)
        self.assertEqual(match({"name": "10", "level": "Blue"}, index, ways, EU_DIFFICULTY), [0])   # not the black 10
        self.assertEqual(match({"name": "103d (ski route)", "level": "Expert"}, index, ways, EU_DIFFICULTY), [1])
        self.assertEqual(match({"name": "11", "level": "Blue"}, index, ways, EU_DIFFICULTY), [])
