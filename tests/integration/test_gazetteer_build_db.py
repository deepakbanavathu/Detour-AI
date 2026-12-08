"""The place index build (import/build_gazetteer.sql) against a real database with the osm.* import tables.

It must finish in minutes, not an hour; survive an area that arrived without a geometry; and leave every class, the
aliases and the road links in place. On a full city the first version did neither: one statement looked every named
road up with a scan of all roads (about an hour, silently), and one area with no geometry stopped the build before a
single alias was written, so the index held road names only and no search matched anything.

Runs inside one transaction and rolls it back, so the database is left exactly as it was. Runs with DETOUR_DB set.
"""
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.db
SCRIPT = Path(__file__).resolve().parents[2] / "import" / "build_gazetteer.sql"
BUDGET_S = 120                                   # the whole build; the one-pass link takes seconds, the old one about an hour
NO_GEOMETRY = "Pytest Area Without Geometry"


def build_sql() -> str:
    """The script as SQL alone: psql's own commands (lines starting with a backslash) are for psql."""
    return "\n".join(line for line in SCRIPT.read_text(encoding="utf-8").splitlines() if not line.startswith("\\"))


def test_the_script_is_plain_sql_once_psql_commands_are_dropped():
    sql = build_sql()
    assert not any(line.startswith("\\") for line in sql.splitlines()) and "INSERT INTO geo.gazetteer_alias" in sql


def test_the_place_index_builds_whole_in_time_and_skips_an_area_without_geometry(db):
    c = db
    if c.execute("SELECT to_regclass('osm.highway') AS t").fetchone()["t"] is None:
        pytest.skip("the osm.* import tables are not in this database")
    c.rollback()
    try:
        c.execute(f"SET LOCAL statement_timeout = '{BUDGET_S}s'")
        c.execute("INSERT INTO osm.place_area (osm_id, osm_type, name, kind, tags, geom) VALUES (-424242, 'R', %s, 'LANDUSE', '{}'::jsonb, NULL)", (NO_GEOMETRY,))
        started = time.monotonic()
        c.execute(build_sql())
        took = time.monotonic() - started
        assert took < BUDGET_S, f"the build took {took:.0f} s"

        # every class the import tables can supply is there, and the area without a geometry is not
        have = {r["feature_class"]: r["n"] for r in c.execute("SELECT feature_class, count(*) AS n FROM geo.gazetteer GROUP BY 1").fetchall()}
        # a name counts when it has letters in any script the index stores (geo.norm_alias, migration 023)
        points = {r["kind"]: r["n"] for r in c.execute(
            "SELECT kind, count(*) AS n FROM osm.place_point WHERE kind IN ('JUNCTION','SIGNAL','LANDMARK') AND geo.norm_alias(name) IS NOT NULL GROUP BY 1").fetchall()}
        shapes = {r["what"]: r["n"] for r in c.execute(
            """SELECT CASE WHEN kind IN ('POI', 'BUILDING') THEN 'outline' ELSE 'area' END AS what, count(*) AS n
               FROM osm.place_area WHERE geom IS NOT NULL AND geo.norm_alias(name) IS NOT NULL GROUP BY 1""").fetchall()}
        assert have.get("ROAD", 0) > 0
        assert {k: have.get(k, 0) for k in points if k != "LANDMARK"} == {k: n for k, n in points.items() if k != "LANDMARK"}
        # a landmark is a named point, or the outline of a place of interest or of a named building
        assert have.get("LANDMARK", 0) == points.get("LANDMARK", 0) + shapes.get("outline", 0)
        assert have.get("AREA", 0) >= shapes.get("area", 0)
        assert c.execute("SELECT count(*) AS n FROM geo.gazetteer WHERE canonical = %s", (NO_GEOMETRY,)).fetchone()["n"] == 0

        # search reads the aliases: every feature with a name of three letters or more has at least its own
        assert c.execute("SELECT count(*) AS n FROM geo.gazetteer_alias").fetchone()["n"] >= sum(have.values()) * 0.9
        assert c.execute(
            """SELECT count(*) AS n FROM geo.gazetteer g
               WHERE length(geo.norm_alias(g.canonical)) >= 3 AND NOT EXISTS (SELECT 1 FROM geo.gazetteer_alias a WHERE a.gaz_id = g.gaz_id)""").fetchone()["n"] == 0

        # every stretch of a named road is linked to that road's feature (a name with no Latin letters has no feature)
        links = c.execute(
            """SELECT count(*) FILTER (WHERE e.road_gaz_id IS NOT NULL) AS linked,
                      count(*) FILTER (WHERE e.road_gaz_id IS NULL) AS missing,
                      count(*) FILTER (WHERE g.gaz_id IS NOT NULL AND geo.norm_name(g.canonical) <> geo.norm_name(h.tags->>'name')) AS wrong
               FROM net.edge e JOIN osm.highway h ON h.way_id = e.osm_way_id
               LEFT JOIN geo.gazetteer g ON g.gaz_id = e.road_gaz_id
               WHERE geo.norm_name(h.tags->>'name') IS NOT NULL""").fetchone()
        assert links["linked"] > 0 and links["missing"] == 0 and links["wrong"] == 0
    finally:
        c.rollback()
