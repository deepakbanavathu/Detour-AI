"""Lane counts and widths on the road network, against a real database with the osm.* import tables.

A road with no lane tag must not be given a lane count. The first import capped the tag with LEAST(tag, 8), and
PostgreSQL's LEAST ignores NULL, so every untagged road became 8 lanes and 24.5 m wide (97.9% of Hyderabad) and the
class defaults were never used. The rule is now net.lanes_from_tag and net.class_width (migration 021), used by the
import and by the in-place correction; these tests hold the stored network to that rule.

Reads only. Runs with DETOUR_DB set.
"""
import pytest

pytestmark = pytest.mark.db


@pytest.mark.parametrize("tag, lanes", [
    (None, None), ("", None), ("0", None), ("two", None), ("Street No 5", None),      # no usable number: untagged
    ("1", 1), ("2", 2), ("2;3", 2), ("4 lanes", 4), ("8", 8),
    ("10", 8), ("543", 8), ("99999999999", 8),                                         # a real number above 8 is capped
])
def test_a_lane_tag_becomes_a_lane_count_only_when_it_holds_a_usable_number(db, tag, lanes):
    assert db.execute("SELECT net.lanes_from_tag(%s::text) AS n", (tag,)).fetchone()["n"] == lanes
    db.rollback()


def test_every_road_class_has_a_default_width_and_small_streets_are_narrower_than_main_roads(db):
    w = {r["hw"]: r["w"] for r in db.execute(
        """SELECT hw, net.class_width(hw) AS w FROM unnest(ARRAY['motorway','trunk','primary','secondary','tertiary',
           'unclassified','residential','living_street','service','track']) AS hw""").fetchall()}
    db.rollback()
    assert all(v is not None and v > 0 for v in w.values())
    assert w["motorway"] >= w["primary"] > w["secondary"] > w["tertiary"] > w["residential"] > w["living_street"] > w["service"]
    assert w["track"] == 5.0                                                           # anything not listed


def _tables(c) -> bool:
    return c.execute("SELECT to_regclass('osm.highway') AS t").fetchone()["t"] is not None


def test_no_road_without_a_lane_tag_carries_a_lane_count(db):
    c = db
    if not _tables(c):
        pytest.skip("the osm.* import tables are not in this database")
    r = c.execute(
        """SELECT count(*) FILTER (WHERE e.lanes IS DISTINCT FROM net.lanes_from_tag(t.tags->>'lanes')) AS wrong,
                  count(*) FILTER (WHERE e.lanes IS NULL) AS untagged, count(*) AS n
           FROM net.edge e JOIN osm.highway t ON t.way_id = e.osm_way_id""").fetchone()
    c.rollback()
    assert r["wrong"] == 0, f"{r['wrong']} of {r['n']} edges carry a lane count their tag does not give"
    assert r["untagged"] > 0                       # a real city has untagged roads; none would mean the rule is not applied


def test_an_inferred_width_follows_the_lanes_or_the_road_class_and_says_which(db):
    c = db
    if not _tables(c):
        pytest.skip("the osm.* import tables are not in this database")
    r = c.execute(
        """SELECT count(*) FILTER (WHERE d.width_src = 'LANES_INFER' AND (e.lanes IS NULL OR abs(d.width_m - (e.lanes * 3.0 + 0.5)) > 0.01)) AS bad_lanes,
                  count(*) FILTER (WHERE d.width_src = 'CLASS_DEFAULT' AND (e.lanes IS NOT NULL OR abs(d.width_m - net.class_width(e.highway)) > 0.01)) AS bad_class,
                  count(*) FILTER (WHERE d.width_src = 'CLASS_DEFAULT') AS by_class,
                  count(*) FILTER (WHERE d.width_m >= 24.5 AND d.width_src IN ('LANES_INFER', 'CLASS_DEFAULT') AND e.lanes IS DISTINCT FROM 8) AS phantom_highways
           FROM net.edge e JOIN net.edge_dim d USING (edge_id)""").fetchone()
    c.rollback()
    assert (r["bad_lanes"], r["bad_class"], r["phantom_highways"]) == (0, 0, 0), dict(r)
    assert r["by_class"] > 0


def test_flags_and_who_fits_follow_the_stored_lanes_and_width(db):
    c = db
    if not _tables(c):
        pytest.skip("the osm.* import tables are not in this database")
    r = c.execute(
        """SELECT count(*) FILTER (WHERE d.median IS DISTINCT FROM COALESCE(e.lanes >= 4 AND e.oneway, false)) AS median,
                  count(*) FILTER (WHERE d.filterable IS DISTINCT FROM (COALESCE(e.lanes, 1) >= 2 AND d.width_m >= 6.5 AND COALESCE(t.tags->>'motorcycle', 'yes') <> 'no')) AS filterable,
                  count(*) FILTER (WHERE d.alley IS DISTINCT FROM (d.width_m < 2.5)) AS alley,
                  count(*) FILTER (WHERE d.static_mask <> (net.static_mask(e.oneway, d.width_m, d.clearance_m, d.max_gvw_t, d.layout_private) & d.access_mask)) AS mask
           FROM net.edge e JOIN net.edge_dim d USING (edge_id) JOIN osm.highway t ON t.way_id = e.osm_way_id""").fetchone()
    c.rollback()
    assert dict(r) == {"median": 0, "filterable": 0, "alley": 0, "mask": 0}
