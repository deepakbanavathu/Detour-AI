"""The import and the migration share one lane and width rule (no database needed).

The rule itself is tested against a database in tests/integration/test_network_dims_db.py. This file holds the wiring:
the import script must call the two functions migration 021 defines, and must not cap a nullable lane count with LEAST,
which is how every road without a lane tag became 8 lanes.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = (ROOT / "import" / "build_network.sql").read_text(encoding="utf-8")
MIGRATION = (ROOT / "db" / "migrations" / "021_lane_width_defaults.sql").read_text(encoding="utf-8")


def code(sql: str) -> str:
    """The statements without their comments."""
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def test_the_import_takes_lanes_and_class_widths_from_the_shared_functions():
    build = code(BUILD)
    assert "net.lanes_from_tag(tags->>'lanes') AS lanes" in build
    assert "net.class_width(e.highway)" in build
    for name in ("net.lanes_from_tag", "net.class_width"):
        assert re.search(rf"CREATE OR REPLACE FUNCTION {re.escape(name)}\(", MIGRATION), name


def test_neither_script_caps_a_lane_count_with_least_or_greatest():
    for sql in (code(BUILD), code(MIGRATION)):
        assert not re.search(r"(LEAST|GREATEST)\s*\([^)]*lanes", sql, re.IGNORECASE)


def test_the_class_default_table_is_written_once():
    assert "WHEN 'living_street' THEN 3.5" in code(MIGRATION)
    assert "WHEN 'living_street' THEN 3.5" not in code(BUILD)          # the width default; the speed default (THEN 20) stays


def test_the_import_builds_the_connected_network_record_after_who_fits_is_final():
    build = code(BUILD)
    masks, corrections, reach = build.index("SET static_mask = net.static_mask("), build.index("net.apply_corrections()"), build.index("net.recompute_reach()")
    assert masks < corrections < reach


def test_the_route_lookup_needs_the_road_to_fit_and_to_be_part_of_the_network():
    from app import routing
    sql = routing._SNAP_SQL
    assert "(d.static_mask & %(bit)s) > 0 AND (d.reach_mask & %(bit)s) > 0" in sql
    assert "ORDER BY e.geom <-> ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)" in sql       # still ordered by the point itself

