"""Route search for one vehicle or several, and the roads near a point."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from .. import maps, profiles, routing
from ..db import conn
from ..deps import _latlng

router = APIRouter()


def _via(edges: list[dict], n: int = 3) -> list[str]:
    """The road names a driver would recognise: the n named roads carrying the most distance, in route order."""
    total: dict[str, float] = {}
    first: dict[str, int] = {}
    for i, e in enumerate(edges):
        name = e.get("name")
        if name:
            total[name] = total.get(name, 0.0) + float(e["length_m"])
            first.setdefault(name, i)
    top = sorted(total, key=lambda k: total[k], reverse=True)[:n]
    return sorted(top, key=lambda k: first[k])


def _snap_dict(s: routing.Snap) -> dict:
    return {"node_id": s.node_id, "edge_id": s.edge_id, "lat": s.lat, "lng": s.lng, "dist_m": round(s.dist_m, 1)}


# ---------------------------------------------------------------- routing

@router.get("/v1/route")
def get_route(
    profile: str = Query("4W_HATCH", description="2W, 3W, 4W_HATCH, 4W_SUV, LCV, HCV, BUS"),
    from_: Annotated[str, Query(alias="from", description="lat,lng")] = ...,
    to: Annotated[str, Query(description="lat,lng")] = ...,
    include_origin: bool = Query(False, description="put the origin in the Maps URL (fleets); commuters use phone position"),
    fresh: bool = Query(False, description="compute even if the answer is remembered (used to time the real search)"),
):
    try:
        p = profiles.get(profile)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    origin, dest = _latlng(from_), _latlng(to)
    try:
        r = routing.route(p, origin, dest, fresh=fresh)
    except routing.NoRoute as e:
        raise HTTPException(404, str(e)) from None
    pins = maps.waypoints(r.edges)
    return {
        "profile": r.profile,
        "distance_m": round(r.distance_m, 1),
        "duration_s": round(r.duration_s, 1),
        "snap_from": _snap_dict(r.snap_from),
        "snap_to": _snap_dict(r.snap_to),
        "bbox_expansions": r.bbox_expansions,
        "via": _via(r.edges),
        "maps_url": maps.maps_url(p.code, dest, pins, origin if include_origin else None),
        "waze_url": maps.waze_url(dest),
        "waypoints": [{"lat": a, "lng": b} for a, b in pins],
        "geometry": r.geometry,
        "edges": r.edges,
    }


@router.get("/v1/route/compare")
def compare(
    from_: Annotated[str, Query(alias="from")] = ...,
    to: Annotated[str, Query()] = ...,
    profiles_: Annotated[str, Query(alias="profiles")] = "2W,4W_HATCH",
):
    """The demo moment: the same two points for several profiles, side by side."""
    origin, dest = _latlng(from_), _latlng(to)
    codes = [c for c in profiles_.split(",") if c.strip()][:7]

    def one(code: str):
        try:
            p = profiles.get(code)
            return p.code, routing.route(p, origin, dest), p
        except (ValueError, routing.NoRoute) as e:
            return code.upper(), e, None

    with ThreadPoolExecutor(max_workers=min(4, len(codes) or 1)) as pool:     # each vehicle on its own connection
        results = list(pool.map(one, codes))
    out: dict[str, dict] = {}
    for code, r, p in results:
        if p is None:
            out[code] = {"error": str(r)}
            continue
        out[p.code] = {
            "distance_m": round(r.distance_m, 1),
            "duration_s": round(r.duration_s, 1),
            "edge_ids": [e["edge_id"] for e in r.edges],
            "via": _via(r.edges),
            "maps_url": maps.maps_url(p.code, dest, maps.waypoints(r.edges)), "waze_url": maps.waze_url(dest),
            "geometry": r.geometry,
            "snap_from": _snap_dict(r.snap_from),
            "snap_to": _snap_dict(r.snap_to),
        }
    sets = {k: set(v["edge_ids"]) for k, v in out.items() if "edge_ids" in v}
    if len(sets) >= 2:
        for k, s in sets.items():
            others = set().union(*(o for kk, o in sets.items() if kk != k))
            out[k]["edges_only_this_profile"] = sorted(s - others)
    return out


@router.get("/v1/edges/near")
def edges_near(at: Annotated[str, Query(description="lat,lng")] = ..., radius_m: int = Query(60, ge=5, le=500)):
    """Edges near a point with their dimensions and dynamic state (used to pick the demo gate)."""
    lat, lng = _latlng(at)
    with conn() as c:
        rows = c.execute(
            """
            SELECT e.edge_id, e.name, e.highway, e.oneway, e.length_m, d.width_m, d.width_src, d.clearance_m,
                   d.filterable, d.alley, d.layout_private, d.static_mask,
                   (SELECT string_agg(p.code, ',' ORDER BY p.profile_id) FROM net.vehicle_profile p
                     WHERE (d.static_mask & (1 << p.profile_id)) > 0) AS open_to,
                   y.gate_state, y.two_wheeler_gap, y.zone_penalty_fwd, y.zone_penalty_rev, y.zone_mask,
                   ST_Distance(e.geom::geography, ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)::geography) AS dist_m,
                   ST_AsGeoJSON(e.geom)::json AS geometry
            FROM net.edge e JOIN net.edge_dim d USING (edge_id) JOIN net.edge_dynamic y USING (edge_id)
            WHERE ST_DWithin(e.geom::geography, ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)::geography, %(r)s)
            ORDER BY dist_m LIMIT 20
            """,
            {"lat": lat, "lng": lng, "r": radius_m},
        ).fetchall()
    return rows
