"""The nearest-road lookup that starts and ends every route, against a real database with a road network.

Every route calculation runs it twice and a route card runs up to eight calculations, so it has to cost milliseconds.
The first version ordered by the distance to a point that came from a joined row; PostgreSQL cannot walk the spatial
index in that order, so it read and sorted every stretch of road in the city (about half a second each time on
Hyderabad). The lookup must be answered from the spatial index, and must still return the nearest road the vehicle
may use.

Reads only. Runs with DETOUR_DB set.
"""
import pytest

from app import profiles, routing

pytestmark = pytest.mark.db

MADHAPUR = (17.4486, 78.3908)
BANJARA_HILLS = (17.4126, 78.4480)
OUTSIDE_THE_CITY = (17.0, 78.0)

# the nearest usable road worked out the slow, obvious way: measure every stretch the vehicle fits and can leave
# (reach_mask, migration 022) and take the smallest distance
EVERY_ROAD = """
SELECT e.edge_id, ST_Distance(e.geom, ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)) AS deg
FROM net.edge e JOIN net.edge_dim d USING (edge_id)
WHERE (d.static_mask & %(bit)s) > 0 AND (d.reach_mask & %(bit)s) > 0
ORDER BY 2, 1 LIMIT 3
"""


def plan(c, sql: str, args: dict) -> str:
    return "\n".join(next(iter(r.values())) for r in c.execute("EXPLAIN " + sql, args).fetchall())


def test_the_nearest_road_lookup_is_answered_from_the_spatial_index(db):
    c = db
    for code in ("2W", "HCV"):
        text = plan(c, routing._SNAP_SQL, {"lat": MADHAPUR[0], "lng": MADHAPUR[1], "bit": profiles.get(code).bit})
        assert "Order By: (geom <->" in text, text          # the index hands the roads over nearest first
        assert "Seq Scan on edge" not in text and "Sort" not in text, text
    c.rollback()


@pytest.mark.parametrize("point", [MADHAPUR, BANJARA_HILLS, OUTSIDE_THE_CITY])
def test_the_lookup_returns_the_nearest_road_the_vehicle_may_use(db, point):
    c = db
    for code in ("2W", "HCV"):
        p = profiles.get(code)
        got = routing._snap(c, p, *point)
        nearest = c.execute(EVERY_ROAD, {"lat": point[0], "lng": point[1], "bit": p.bit}).fetchall()
        tied = {r["edge_id"] for r in nearest if r["deg"] - nearest[0]["deg"] < 1e-12}      # roads meeting at a junction are equally near
        assert got.edge_id in tied, (code, point, got, nearest)
        m = c.execute("SELECT static_mask, reach_mask FROM net.edge_dim WHERE edge_id = %s", (got.edge_id,)).fetchone()
        assert m["static_mask"] & p.bit and m["reach_mask"] & p.bit
        assert got.dist_m >= 0 and got.node_id in c.execute("SELECT ARRAY[src, dst] AS ends FROM net.edge WHERE edge_id = %s", (got.edge_id,)).fetchone()["ends"]
    c.rollback()
