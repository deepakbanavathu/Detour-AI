"""Which roads a vehicle can leave (net.edge_dim.reach_mask, migration 022), against a real database.

A route used to start on the nearest road the vehicle fits, even when that road joins nothing: a stray road in the
map, a compound's internal roads, or a pocket enclosed by gated-layout roads that vans, trucks and buses may not
enter. A pin beside one got "no path". The record marks, per vehicle, the edges of the connected network, and the
route lookup only takes those.

Nothing is left behind: every test that writes does so inside a transaction it rolls back. Runs with DETOUR_DB set.
"""
import pytest

from app import profiles, routing

pytestmark = pytest.mark.db

# a small network in pgRouting's edge form: a two-way chain 1-2-3-4-5-6, a one-way spur 3 -> 50 that cannot be left,
# and a two-way road 100-101 joined to nothing
GRAPH = """
SELECT id, source, target, 1::float8 AS cost, rc::float8 AS reverse_cost FROM (VALUES
  (1, 1, 2, 1), (2, 2, 3, 1), (3, 3, 4, 1), (4, 4, 5, 1), (5, 5, 6, 1),
  (6, 3, 50, -1),
  (7, 100, 101, 1)) AS g(id, source, target, rc)
"""
# start pins of sample trips that had no route for any vehicle, or for vans, trucks and buses, on Hyderabad
PINS = [
    ("2W", (17.44634, 78.32078), (17.49844, 78.36968)),      # starts beside a road that joins nothing
    ("2W", (17.50003, 78.4014), (17.36743, 78.40594)),       # ends beside a compound's internal roads
    ("HCV", (17.43358, 78.38279), (17.49206, 78.30307)),     # ends in a pocket inside private roads
    ("HCV", (17.47041, 78.37826), (17.53781, 78.39663)),
    ("HCV", (17.34689, 78.42089), (17.43797, 78.36754)),
    ("HCV", (17.5038, 78.48196), (17.45507, 78.44133)),
]


def _nodes(c, min_part: int) -> set[int]:
    return {r["node"] for r in c.execute("SELECT node FROM net.reach_parts(%s, %s)", (GRAPH, min_part)).fetchall()}


def test_the_largest_part_always_counts_and_a_road_that_cannot_be_left_never_does(db):
    got = _nodes(db, 1000)                           # no part is anywhere near 1,000 junctions
    db.rollback()
    assert got == {1, 2, 3, 4, 5, 6}                 # the chain; not the one-way spur's end, not the stray road


def test_another_part_counts_once_it_is_large_enough(db):
    assert _nodes(db, 2) == {1, 2, 3, 4, 5, 6, 100, 101}      # a second network of two junctions, when two is enough
    assert 50 in _nodes(db, 1)                                # the spur's end is a part of one junction: it counts only at one
    db.rollback()


def _computed(c) -> bool:
    return c.execute("SELECT computed_version > 0 AS done FROM net.reach_state").fetchone()["done"]


def test_the_stored_record_is_the_rule_applied_to_who_fits(db):
    c = db
    c.rollback()
    if not _computed(c):
        pytest.fail("the connected-network record has never been built on this database (run the migrations)")
    for code in ("2W", "HCV"):
        bit = int(profiles.get(code).bit)
        r = c.execute(
            """
            WITH ok AS MATERIALIZED (SELECT node FROM net.reach_parts(%(g)s))
            SELECT count(*) FILTER (WHERE ((d.reach_mask & %(bit)s) > 0) <> (a.node IS NOT NULL AND b.node IS NOT NULL)) AS wrong,
                   count(*) FILTER (WHERE (d.reach_mask & %(bit)s) = 0) AS cut_off, count(*) AS fits
            FROM net.edge e JOIN net.edge_dim d USING (edge_id)
            LEFT JOIN ok a ON a.node = e.src LEFT JOIN ok b ON b.node = e.dst
            WHERE (d.static_mask & %(bit)s) > 0""",
            {"bit": bit, "g": "SELECT e.edge_id AS id, e.src AS source, e.dst AS target, 1::float8 AS cost, (CASE WHEN e.oneway THEN -1 ELSE 1 END)::float8 AS reverse_cost "
                              f"FROM net.edge e JOIN net.edge_dim d USING (edge_id) WHERE (d.static_mask & {bit}) > 0"}).fetchone()
        assert r["wrong"] == 0, (code, dict(r))
        assert r["cut_off"] < r["fits"] * 0.05, (code, dict(r))       # a network that is mostly cut off means the rule misfired
        never = c.execute("SELECT count(*) AS n FROM net.edge_dim WHERE (reach_mask & %s) > 0 AND (static_mask & %s) = 0", (bit, bit)).fetchone()["n"]
        assert never == 0                                             # in the network implies it fits
    c.rollback()


def test_a_pin_beside_a_road_that_cannot_be_left_still_gets_a_route(db):
    c = db
    inside = c.execute("SELECT EXISTS (SELECT 1 FROM net.node WHERE geom && ST_Expand(ST_SetSRID(ST_MakePoint(78.4014, 17.50003), 4326), 0.01)) AS yes").fetchone()["yes"]
    c.rollback()
    if not inside:
        pytest.skip("the sample pins are in Hyderabad and this network is elsewhere")
    for code, a, b in PINS:
        r = routing.route(profiles.get(code), a, b, fresh=True)
        assert r.distance_m > 1000 and r.edges, (code, a, b)


def test_on_any_city_a_pin_on_a_cut_off_road_snaps_to_a_road_in_the_network(db):
    c = db
    c.rollback()
    for code in ("2W", "HCV"):
        p = profiles.get(code)
        cut = c.execute(
            """SELECT e.edge_id, ST_Y(ST_LineInterpolatePoint(e.geom, 0.5)) AS lat, ST_X(ST_LineInterpolatePoint(e.geom, 0.5)) AS lng
               FROM net.edge e JOIN net.edge_dim d USING (edge_id)
               WHERE (d.static_mask & %(bit)s) > 0 AND (d.reach_mask & %(bit)s) = 0 ORDER BY e.edge_id LIMIT 5""", {"bit": p.bit}).fetchall()
        if not cut:
            c.rollback()
            pytest.skip(f"no road is cut off for {code} in this network")
        for e in cut:
            s = routing._snap(c, p, e["lat"], e["lng"])
            m = c.execute("SELECT static_mask, reach_mask FROM net.edge_dim WHERE edge_id = %s", (s.edge_id,)).fetchone()
            assert s.edge_id != e["edge_id"] and (m["static_mask"] & p.bit) and (m["reach_mask"] & p.bit), (code, dict(e), s)
    c.rollback()


def test_a_change_to_who_fits_makes_the_record_stale_and_the_refresh_the_worker_runs_rebuilds_it(db):
    c = db
    c.rollback()
    if not _computed(c):
        pytest.fail("the connected-network record has never been built on this database (run the migrations)")
    c.rollback()
    try:
        c.execute("SET LOCAL statement_timeout = '10min'")
        before = c.execute("SELECT mask_version FROM net.reach_state").fetchone()["mask_version"]
        edge = c.execute("SELECT edge_id FROM net.edge_dim WHERE reach_mask = 127 ORDER BY edge_id LIMIT 1").fetchone()["edge_id"]
        c.execute("UPDATE net.edge_dim SET static_mask = 1 WHERE edge_id = %s", (edge,))          # now two-wheelers only
        s = c.execute("SELECT mask_version, dirty FROM net.reach_state").fetchone()
        assert s["mask_version"] > before and s["dirty"]
        assert routing.refresh_reach(c) is not None                                               # rebuilt
        assert c.execute("SELECT dirty FROM net.reach_state").fetchone()["dirty"] is False
        assert c.execute("SELECT reach_mask FROM net.edge_dim WHERE edge_id = %s", (edge,)).fetchone()["reach_mask"] == 1
        assert routing.refresh_reach(c) is None                                                   # current: nothing to do
    finally:
        c.rollback()
