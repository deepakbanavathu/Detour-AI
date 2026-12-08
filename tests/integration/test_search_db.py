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


# names whose first word is followed by a full stop, as the map writes them ("Dr. Ambedkar Road", "St. Rita School")
DOTTED = r"""
SELECT canonical FROM geo.gazetteer
WHERE canonical ~ '^[A-Za-z]{2,}\. [A-Za-z]{3,}' AND canonical ~ '^[A-Za-z .]+$'
ORDER BY length(canonical), canonical LIMIT 5
"""


def test_typed_text_is_cleaned_as_the_index_cleans_names(db):
    c = db
    c.rollback()
    for t in ("Dr. Reddy's Lab (Main), Gate-2;", "Punjagutta: Flyover", "అమీర్‌పేట (Ameerpet)", "  Gachibowli   Stadium!! "):
        assert gazetteer.search_text(t) == c.execute("SELECT geo.norm_alias(%s) AS a", (t,)).fetchone()["a"], t


def test_a_name_typed_with_the_full_stop_the_map_writes_is_found(db):
    c = db
    c.rollback()
    names = [r["canonical"] for r in c.execute(DOTTED).fetchall()]
    if not names:
        c.rollback()
        pytest.skip("no name in this index starts with a word and a full stop")
    for name in names:
        typed = name[: name.index(".") + 4]                     # "Dr. Amb"
        found = [r["canonical"].lower() for r in gazetteer.suggest(c, typed, limit=24)]
        assert name.lower() in found, (typed, found[:5])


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


def _near(rows: list[dict], lat: float, lng: float, within_m: float = 300.0) -> bool:
    return any(math.hypot((r["clat"] - lat) * 110540, (r["clng"] - lng) * 111320 * math.cos(math.radians(lat))) <= within_m for r in rows)


def test_a_named_place_drawn_as_an_outline_is_in_the_index_and_can_be_found(db):
    """Hospitals, campuses, parks, malls and lakes are mostly drawn as outlines, not points. The import used to keep an
    outline only when it was a suburb, a boundary or a land-use block, so NIMS, the zoo and Hussain Sagar were absent."""
    c = db
    c.rollback()
    kinds = {r["kind"]: r["n"] for r in c.execute("SELECT kind, count(*) AS n FROM osm.place_area GROUP BY 1").fetchall()}
    assert kinds.get("POI", 0) > 0 and kinds.get("BUILDING", 0) > 0, f"the import holds no outlines of places of interest or named buildings: {kinds}"
    rows = c.execute(
        """SELECT a.name, ST_Y(ST_Centroid(a.geom)) AS lat, ST_X(ST_Centroid(a.geom)) AS lng
           FROM osm.place_area a
           WHERE a.kind = 'POI' AND a.geom IS NOT NULL AND length(a.name) >= 12 AND a.name ~ '^[A-Za-z ]+$'
             AND (SELECT count(*) FROM osm.place_area b WHERE lower(b.name) = lower(a.name)) = 1
             AND NOT EXISTS (SELECT 1 FROM osm.place_point p WHERE lower(p.name) = lower(a.name))
           ORDER BY a.osm_id LIMIT 12""").fetchall()
    assert len(rows) >= 5
    for r in rows:
        assert _near(gazetteer.suggest(c, r["name"]), r["lat"], r["lng"]), r["name"]
    in_index = c.execute("SELECT count(*) AS n FROM geo.gazetteer WHERE feature_class = 'LANDMARK' AND osm_type <> 'n'").fetchone()["n"]
    assert in_index >= (kinds["POI"] + kinds["BUILDING"]) * 0.95
    c.rollback()


def test_a_name_in_another_script_finds_its_place(db):
    """The map carries Telugu, Hindi and Urdu names for some places. They were never loaded, and typed text in those
    scripts was deleted before the lookup."""
    c = db
    c.rollback()
    rows = c.execute(
        """SELECT te, kind, lat, lng FROM (
             SELECT p.tags->>'name:te' AS te, p.kind, ST_Y(p.geom) AS lat, ST_X(p.geom) AS lng,
                    row_number() OVER (PARTITION BY p.kind ORDER BY p.node_id) AS i
             FROM osm.place_point p
             WHERE p.kind IN ('PLACE', 'LANDMARK') AND p.tags ? 'name:te' AND length(p.tags->>'name:te') >= 5
               AND p.tags->>'name:te' ~ '^[\u0C00-\u0C7F ]+$'          -- really Telugu: a few entries hold corrupted text in this tag
               AND (SELECT count(*) FROM osm.place_point q WHERE q.tags->>'name:te' = p.tags->>'name:te') = 1) s
           WHERE i <= 20""").fetchall()
    if not rows:
        c.rollback()
        pytest.skip("this map has no Telugu names")
    for r in rows:
        found = gazetteer.suggest(c, r["te"])
        if r["kind"] == "PLACE":
            # a suburb's point may have given way to the suburb's outline: its Telugu name must still find that area
            assert _near(found, r["lat"], r["lng"], 6000), r["te"]
        else:
            assert _near(found, r["lat"], r["lng"]), r["te"]
    c.rollback()


def test_a_well_known_place_comes_before_a_smaller_namesake(db):
    """Every area used to weigh the same, so "banj" put Banjara Nagar (a neighbourhood) before Banjara Hills (a suburb
    with a Wikidata entry). Importance now follows the map's own place tag and whether the place has a Wikidata entry."""
    c = db
    c.rollback()
    r = c.execute(
        """SELECT min(g.popularity) FILTER (WHERE p.tags->>'place' = 'suburb') AS least_suburb,
                  max(g.popularity) FILTER (WHERE p.tags->>'place' = 'neighbourhood' AND NOT p.tags ? 'wikidata') AS most_neighbourhood,
                  count(*) FILTER (WHERE p.tags->>'place' = 'suburb') AS suburbs
           FROM geo.gazetteer g JOIN osm.place_point p ON g.osm_type = 'n' AND p.node_id = g.osm_id
           WHERE g.feature_class = 'AREA'""").fetchone()
    if not r["suburbs"]:
        c.rollback()
        pytest.skip("this map marks no suburbs")
    assert r["least_suburb"] > (r["most_neighbourhood"] or 0), dict(r)      # no plain neighbourhood in the map: nothing to rank below
    if c.execute("SELECT EXISTS (SELECT 1 FROM geo.gazetteer WHERE canonical = 'Banjara Hills') AS yes").fetchone()["yes"]:
        assert gazetteer.suggest(c, "banj")[0]["canonical"] == "Banjara Hills"
    c.rollback()
