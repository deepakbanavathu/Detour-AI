"""Team routes and their offline route packs."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Header, Query, Request
from pydantic import BaseModel, Field

from .. import packs, profiles, routing
from ..config import CITY_ID
from ..db import conn
from ..deps import _admin, _avoid, _latlng, _public_compute

router = APIRouter()


def _caller(request: Request) -> str:
    """Who is asking, for counting only: the address the tunnel reports, else the first forwarded address, else the
    socket's. Team route ids can be guessed, so a team route is counted per caller: one caller cannot use up the
    allowance of everyone on that route. (A trip is counted by its token, which only its rider holds.)"""
    h = request.headers
    return (h.get("cf-connecting-ip") or (h.get("x-forwarded-for") or "").split(",")[0] or (request.client.host if request.client else "?")).strip()[:64]


class TeamRouteIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    from_: str = Field(alias="from", description="lat,lng")
    to: str = Field(description="lat,lng")
    from_label: str | None = Field(None, max_length=80)
    to_label: str | None = Field(None, max_length=80)
    profile: str = "4W_HATCH"


@router.get("/v1/team-routes")
def team_routes():
    with conn() as c:
        return c.execute(
            """
            SELECT route_id, name, profile, origin_label, dest_label,
                   ST_Y(origin) AS from_lat, ST_X(origin) AS from_lng, ST_Y(dest) AS to_lat, ST_X(dest) AS to_lng
            FROM client.team_route WHERE city_id = %s AND active ORDER BY name, profile
            """,
            (CITY_ID,),
        ).fetchall()


@router.post("/v1/team-routes")
def team_route_add(body: TeamRouteIn, x_admin_token: Annotated[str | None, Header()] = None):
    _admin(x_admin_token)
    try:
        p = profiles.get(body.profile)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    (olat, olng), (dlat, dlng) = _latlng(body.from_), _latlng(body.to)
    with conn() as c:
        row = c.execute(
            """
            INSERT INTO client.team_route (city_id, name, origin, dest, origin_label, dest_label, profile)
            VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326), ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s, %s, %s)
            ON CONFLICT (city_id, name, profile) DO UPDATE
              SET origin = EXCLUDED.origin, dest = EXCLUDED.dest, origin_label = EXCLUDED.origin_label,
                  dest_label = EXCLUDED.dest_label, active = true
            RETURNING route_id
            """,
            (CITY_ID, body.name.strip(), olng, olat, dlng, dlat, body.from_label, body.to_label, p.code),
        ).fetchone()
        c.commit()
    return {"route_id": row["route_id"], "name": body.name.strip(), "profile": p.code}


@router.delete("/v1/team-routes/{route_id}")
def team_route_delete(route_id: int, x_admin_token: Annotated[str | None, Header()] = None):
    _admin(x_admin_token)
    with conn() as c:
        n = c.execute("UPDATE client.team_route SET active = false WHERE route_id = %s AND city_id = %s", (route_id, CITY_ID)).rowcount
        c.commit()
    if not n:
        raise HTTPException(404, "route not found")
    return {"removed": route_id}


# ---------------------------------------------------------------- route packs (offline guidance)

@router.get("/v1/packs/{route_id}")
def pack_get(route_id: int, request: Request, rebuild: bool = False, x_admin_token: Annotated[str | None, Header()] = None):
    """Up to three pre-computed routes for a saved team route, with turn lists and decision points.
    rebuild=true computes them again whatever is stored and is an admin action: route ids can be guessed."""
    if rebuild:
        _admin(x_admin_token)
    try:
        with _public_compute(f"pack:{route_id}:{_caller(request)}", x_admin_token):
            return packs.get(route_id, rebuild)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except (ValueError, routing.NoRoute) as e:
        raise HTTPException(409, str(e)) from None


@router.get("/v1/packs/{route_id}/status")
def pack_status(route_id: int, request: Request, x_admin_token: Annotated[str | None, Header()] = None):
    """Which of the pack's routes is best right now; stale=true means fetch the pack again."""
    try:
        with _public_compute(f"pack:{route_id}:{_caller(request)}", x_admin_token):
            return packs.status(route_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@router.get("/v1/packs/{route_id}/reroute")
def pack_reroute(route_id: int, request: Request, lat: float = Query(..., ge=-90, le=90), lng: float = Query(..., ge=-180, le=180),
                 avoid: str | None = None, x_admin_token: Annotated[str | None, Header()] = None):
    try:
        with _public_compute(f"pack:{route_id}:{_caller(request)}", x_admin_token, reroute=True):
            return packs.team_reroute(route_id, (lat, lng), _avoid(avoid))
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except (ValueError, routing.NoRoute) as e:
        raise HTTPException(409, str(e)) from None
