"""The place search answer sheet and its scorer (no database needed).

The sheet is how search quality is measured: what a person types, and the place it should find. These tests hold the
sheet to its own rules and check the arithmetic of the score; the score itself needs a database and is in
tests/integration/test_search_score_db.py.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import search_score as ss  # noqa: E402

AMEERPET = ss.Query("amee", "Ameerpet", 17.4375, 78.4483, 2000, "first letters", "osm-index")
INORBIT = ss.Query("inorbit mall", "Inorbit Mall", 17.4345, 78.3866, 700, "building", "memory")


def place(name, lat, lng, kind="AREA"):
    return {"canonical": name, "feature_class": kind, "clat": lat, "clng": lng}


def test_the_sheet_has_a_hundred_distinct_queries_inside_the_city_each_with_a_distance():
    rows = ss.load()
    assert len(rows) == 100 and len({r.query for r in rows}) == 100
    assert all(17.20 <= r.lat <= 17.65 and 78.20 <= r.lng <= 78.75 for r in rows)            # the import's bounding box
    assert all(200 <= r.within_m <= 2500 for r in rows)                                      # 2500: an 11.6 km expressway; the airport is 1500
    assert {r.source for r in rows} <= {"osm-index", "memory"}
    assert len({r.group for r in rows}) >= 6 and any(not r.query.isascii() for r in rows)      # local-script queries are in it


def test_a_sheet_with_a_repeated_query_or_a_point_off_the_map_is_refused(tmp_path):
    head = "query,expected,lat,lng,within_m,group,source\n"
    for bad in ("amee,Ameerpet,17.43,78.44,2000,g,memory\namee,Ameerpet,17.43,78.44,2000,g,memory\n",
                "amee,Ameerpet,117.43,78.44,2000,g,memory\n", "amee,Ameerpet,17.43,78.44,0,g,memory\n", " ,Ameerpet,17.43,78.44,2000,g,memory\n"):
        p = tmp_path / "sheet.csv"
        p.write_text(head + bad, encoding="utf-8")
        with pytest.raises(ValueError):
            ss.load(p)


def test_distance_is_about_right_at_city_scale():
    assert 1090 < ss.metres(17.4375, 78.4483, 17.4475, 78.4483) < 1120          # one hundredth of a degree north
    assert 1050 < ss.metres(17.4375, 78.4483, 17.4375, 78.4583) < 1075          # and east, shorter at this latitude
    assert ss.metres(17.4375, 78.4483, 17.4375, 78.4483) == 0


def test_the_position_of_the_right_place_is_the_first_suggestion_near_enough():
    far = place("Ameenapur", 17.5200, 78.3200)
    near = place("Ameerpet", 17.4380, 78.4480)
    assert ss.rank_of(AMEERPET, [near, far]) == 1 and ss.rank_of(AMEERPET, [far, near]) == 2
    assert ss.rank_of(AMEERPET, [far]) is None and ss.rank_of(AMEERPET, []) is None
    assert ss.rank_of(INORBIT, [place("Inorbit Mall Road", 17.4353, 78.3829, "ROAD")]) == 1     # 400 m away: inside 700 m
    assert ss.rank_of(INORBIT, [place("Mindspace", 17.4414, 78.3770, "LANDMARK")]) is None      # 1.3 km away
    ninth = [far] * 8 + [near]
    assert ss.rank_of(AMEERPET, ninth) is None                                                  # a person is shown eight


def test_the_tally_counts_first_first_three_and_first_eight_per_group_and_overall():
    t = ss.tally([(AMEERPET, 1), (AMEERPET, 3), (INORBIT, 8), (INORBIT, None)])
    assert t["first letters"] == {"n": 2, "top1": 1, "top3": 2, "top8": 2}
    assert t["building"] == {"n": 2, "top1": 0, "top3": 0, "top8": 1}
    assert t["all"] == {"n": 4, "top1": 1, "top3": 2, "top8": 3}


def test_falling_below_the_recorded_floor_is_named_and_matching_or_beating_it_is_not():
    floor = {"all": {"n": 4, "top1": 1, "top3": 2, "top8": 3}, "building": {"n": 2, "top1": 0, "top3": 0, "top8": 1}}
    assert ss.below(floor, floor) == []
    better = {"all": {"n": 4, "top1": 2, "top3": 3, "top8": 4}, "building": {"n": 2, "top1": 1, "top3": 1, "top8": 2}}
    assert ss.below(better, floor) == []
    worse = {"all": {"n": 4, "top1": 1, "top3": 2, "top8": 2}, "building": {"n": 2, "top1": 0, "top3": 0, "top8": 0}}
    assert ss.below(worse, floor) == ["all: top 8 was 3 of 4, now 2 of 4", "building: top 8 was 1 of 2, now 0 of 2"]
    assert ss.below({"all": floor["all"]}, floor) == ["building: the group is no longer in the sheet"]


def test_the_report_lists_what_was_not_found_and_what_was_found_late():
    text = ss.report([(AMEERPET, 2, [place("Ameenapur", 17.52, 78.32), place("Ameerpet", 17.438, 78.448)]), (INORBIT, None, [])], "2026-12-07")
    assert "| All | 2 | 0 | 1 | 1 |" in text
    assert "| inorbit mall | Inorbit Mall | nothing | memory |" in text
    assert "| amee | Ameerpet | 2 | Ameenapur (area) |" in text
