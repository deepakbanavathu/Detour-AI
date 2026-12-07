"""Place search scored against the answer sheet, on a real database with Hyderabad's place index.

The sheet (tests/data/search_queries.csv) and the recorded floor (tests/data/search_baseline.json) are the
measure: a change to the import, the index or the ranking must find at least what was found before, per kind of query.
Raise the floor with `python scripts/search_score.py --write-baseline` when search gets better.

Reads only. Runs with DETOUR_DB set.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import search_score as ss  # noqa: E402

pytestmark = pytest.mark.db


def test_search_finds_at_least_what_it_found_when_the_floor_was_recorded(db):
    c = db
    c.rollback()
    here = c.execute("SELECT EXISTS (SELECT 1 FROM geo.gazetteer WHERE lower(canonical) = 'ameerpet' AND geom && ST_Expand(ST_SetSRID(ST_MakePoint(78.4483, 17.4375), 4326), 0.05)) AS yes").fetchone()["yes"]
    c.rollback()
    if not here:
        pytest.skip("the answer sheet is for Hyderabad and this place index is another city's, or is empty")
    floor = json.loads(ss.BASELINE.read_text(encoding="utf-8"))["found"]
    results = ss.run(c, ss.load())
    c.rollback()
    now = ss.tally([(q, r) for q, r, _ in results])
    assert now["all"]["n"] == 100
    assert ss.below(now, floor) == [], f"search finds less than the recorded floor: {now['all']} against {floor['all']}"
