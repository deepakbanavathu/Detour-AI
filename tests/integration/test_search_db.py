"""Type-ahead place search against a real database with a place index.

A city's index holds many places twice: an area and a point of the same name a few metres apart. Suggestions merge the
two. The merge once read a column the suggestion query does not return, so typing the start of any such name ("amee",
"hitec") answered with a server error, while names stored once ("apollo") worked.

Reads only. Runs with DETOUR_DB set.
"""
import math

import pytest

from app import gazetteer

pytestmark = pytest.mark.db

# names in the index at least twice, as different kinds of place, within the distance the merge treats as one place
TWICE = """
SELECT a.canonical
FROM geo.gazetteer a JOIN geo.gazetteer b
  ON lower(b.canonical) = lower(a.canonical) AND b.gaz_id > a.gaz_id AND b.feature_class <> a.feature_class
WHERE length(a.canonical) >= 6 AND a.canonical ~ '^[A-Za-z ]+$'
  AND ST_DWithin(ST_Centroid(a.geom)::geography, ST_Centroid(b.geom)::geography, %s)
GROUP BY a.canonical ORDER BY a.canonical LIMIT 5
"""


def test_typing_the_start_of_a_name_the_index_holds_twice_suggests_it_once(db):
    c = db
    c.rollback()
    names = [r["canonical"] for r in c.execute(TWICE, (gazetteer.SAME_PLACE_M,)).fetchall()]
    if not names:
        c.rollback()
        pytest.skip("no place is in this index twice")
    for name in names:
        out = gazetteer.suggest(c, name[:4])                     # must answer, whatever it finds
        assert isinstance(out, list)
        whole = gazetteer.suggest(c, name, limit=24)
        same = [r for r in whole if r["canonical"].lower() == name.lower()]
        assert same, name
        for i, x in enumerate(same):                             # no two entries of that name at the same place
            for y in same[i + 1:]:
                apart = math.hypot((x["clat"] - y["clat"]) * 110540, (x["clng"] - y["clng"]) * 111320 * math.cos(math.radians(x["clat"])))
                assert apart > gazetteer.SAME_PLACE_M, (name, x["gaz_id"], y["gaz_id"])
    c.rollback()
