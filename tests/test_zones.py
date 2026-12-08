"""How far a single-place advisory's zone reaches around its place (zones.resolve_zone, the AT path)."""
from datetime import datetime, timezone

import pytest

from app import gazetteer, zones
from app.gazetteer import Anchor

POINT = "SRID=4326;POINT(78.4740 17.4239)"
OUTLINE = "SRID=4326;MULTIPOLYGON(((78.46 17.41,78.48 17.41,78.48 17.44,78.46 17.44,78.46 17.41)))"


def _zone_buffer(monkeypatch, feature_class: str, geom_wkt: str) -> float:
    """Build a waterlogging zone AT one place with the database calls replaced; return the buffer the zone was drawn with."""
    seen = {}

    def buffer_zone(c, src, srid, buffer_m, cut):
        seen["buffer_m"] = buffer_m
        return "SRID=4326;POLYGON EMPTY", "SRID=32644;POLYGON EMPTY"

    monkeypatch.setattr(zones, "_utm_srid", lambda c, city_id: 32644)
    monkeypatch.setattr(zones, "_buffer_zone", buffer_zone)
    monkeypatch.setattr(zones, "_h3_cover", lambda c, g: [])
    monkeypatch.setattr(gazetteer, "resolve", lambda c, text, *a, **k: Anchor(
        text=text, gaz_id=1, canonical=text, feature_class=feature_class, geom_wkt=geom_wkt, score=0.9, runner_up=0.1))
    ir = {"event_type": "HAZARD", "cause": "WATERLOGGING", "confidence": 0.9, "vehicle_scope": None,
          "anchors": [{"role": "AT", "text": "the place"}]}
    zones.resolve_zone(None, ir, datetime(2026, 12, 8, tzinfo=timezone.utc), 1.0)
    return seen["buffer_m"]


@pytest.mark.parametrize("feature_class, geom_wkt, expected", [
    ("LANDMARK", POINT, 80 + 80),      # a place drawn as a point: its own size is a guess (80 m), then the cause's buffer
    ("JUNCTION", POINT, 90 + 80),
    ("LANDMARK", OUTLINE, 80),         # a lake or a campus drawn as an outline already covers itself: only the cause's buffer
    ("AREA", OUTLINE, 80),             # as a suburb's outline always was
])
def test_an_outline_is_not_widened_by_the_size_guessed_for_a_point(monkeypatch, feature_class, geom_wkt, expected):
    assert _zone_buffer(monkeypatch, feature_class, geom_wkt) == expected
