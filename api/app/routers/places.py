"""Place search and lookup."""
from __future__ import annotations

from fastapi import APIRouter, Query

from .. import gazetteer, geocode
from ..config import CITY_ID
from ..db import conn
from ..deps import _city, _latlng

router = APIRouter()


# ---------------------------------------------------------------- places

@router.get("/v1/places/resolve")
def places_resolve(q: str = Query(..., min_length=2, max_length=80), near: str | None = Query(None, description="lat,lng")):
    near_wkt = None
    if near:
        lat, lng = _latlng(near)
        near_wkt = f"SRID=4326;POINT({lng} {lat})"
    with conn() as c:
        try:
            a = gazetteer.resolve(c, q, CITY_ID, near_wkt)
            resolved = {"gaz_id": a.gaz_id, "canonical": a.canonical, "feature_class": a.feature_class,
                        "score": round(a.score, 3), "runner_up": round(a.runner_up, 3)}
        except gazetteer.Unresolved:
            resolved = None
        cands = gazetteer.candidates(c, q, CITY_ID)
        ids = [x["gaz_id"] for x in cands]
        geoms = {}
        if ids:
            for r in c.execute("SELECT gaz_id, ST_AsGeoJSON(ST_Centroid(geom))::json AS g FROM geo.gazetteer WHERE gaz_id = ANY(%s)", (ids,)).fetchall():
                geoms[r["gaz_id"]] = r["g"]
    return {"query": q, "normalized": gazetteer.normalize(q), "resolved": resolved,
            "candidates": [{"gaz_id": x["gaz_id"], "canonical": x["canonical"], "feature_class": x["feature_class"],
                            "score": round(float(x["score"]), 3), "centroid": geoms.get(x["gaz_id"])} for x in cands]}


@router.get("/v1/places/suggest")
def places_suggest(q: str = Query(..., min_length=2, max_length=80)):
    """Suggestions while a name is being typed: the city's own gazetteer first, then an OpenStreetMap search for the rest."""
    with conn() as c:
        rows = gazetteer.suggest(c, q, CITY_ID)
    out = [{"gaz_id": r["gaz_id"], "name": r["canonical"], "kind": r["feature_class"].lower(), "lat": r["clat"], "lng": r["clng"],
            "source": "gazetteer", "near": None} for r in rows]
    if len(out) < 3:
        have = {o["name"].lower() for o in out}
        out += [x for x in geocode.search(q, _city()["bbox"]) if x["name"].lower() not in have][: 8 - len(out)]
    return {"query": q, "suggestions": out}
