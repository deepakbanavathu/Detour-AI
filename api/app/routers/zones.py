"""Advisories, zones of avoidance, crowd reports and the road brief."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, HTTPException, Header, Query
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from .. import brief as briefmod, gazetteer, pipeline, zones
from ..config import CITY_ID
from ..db import conn
from ..deps import _admin, _city

router = APIRouter()


# ---------------------------------------------------------------- advisories -> zones

class PasteIn(BaseModel):
    text: str = Field(min_length=8, max_length=2000)
    source_handle: str = Field("@paste", max_length=60)
    source_cred: float = Field(0.8, ge=0, le=1)
    ts_published: datetime | None = None
    commit: bool = Field(False, description="save the zone and project it onto edges (admin token required); false = dry run")
    force_status: str | None = Field(None, pattern="^(ACTIVE|CANDIDATE)$")


@router.post("/v1/advisories/paste")
def advisory_paste(body: PasteIn, x_admin_token: Annotated[str | None, Header()] = None):
    """A pasted post becomes a polygon. Without the admin token this is always a dry run: nothing is saved, routed
    around, sent to subscribers or published. Saving a zone is an admin action."""
    if body.commit or body.force_status:
        _admin(x_admin_token)
    ts = body.ts_published or datetime.now(timezone.utc)
    with conn() as c:
        msg_id = None
        if body.commit:
            norm = gazetteer.normalize(body.text)
            ext_id = hashlib.sha256(f"{norm}|{body.source_handle}|{int(ts.timestamp() // 600)}".encode()).hexdigest()[:32]
            msg_id, _ = pipeline.store_message(c, "PASTE", body.source_handle, body.source_cred, ext_id, ts, body.text, norm, CITY_ID)
            c.commit()
        return pipeline.process_sentence(c, msg_id, body.text, body.source_cred, ts, commit=body.commit, force_status=body.force_status)


@router.get("/v1/zones")
def get_zones(bbox: Annotated[str, Query(description="min_lng,min_lat,max_lng,max_lat")] = ..., include_candidates: bool = False):
    try:
        minx, miny, maxx, maxy = (float(x) for x in bbox.split(","))
    except ValueError:
        raise HTTPException(400, "bbox must be min_lng,min_lat,max_lng,max_lat") from None
    if (maxx - minx) * (maxy - miny) > 0.25:
        raise HTTPException(400, "bbox too large")
    statuses = ("ACTIVE", "DECAYING", "CANDIDATE") if include_candidates else ("ACTIVE", "DECAYING")
    with conn() as c:
        rows = c.execute(
            """
            SELECT zone_id, event_type, cause, status, origin, penalty_factor, confidence, bearing_center, bearing_halfwidth,
                   corroborations, valid_from, valid_to, created_at, ST_AsGeoJSON(geom)::json AS geometry,
                   ST_Y(ST_PointOnSurface(geom)) AS lat, ST_X(ST_PointOnSurface(geom)) AS lng,
                   (SELECT a.ir FROM ingest.advisory_ir a WHERE a.ir_id = z.ir_id) AS ir
            FROM geo.zone_of_avoidance z
            WHERE city_id = %s AND status = ANY(%s) AND valid_to > now()
              AND geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
            ORDER BY zone_id DESC
            """,
            (CITY_ID, list(statuses), minx, miny, maxx, maxy),
        ).fetchall()
    for r in rows:
        r["where"] = briefmod._where(r["ir"], r["zone_id"])
        r["until"] = briefmod._clock(r["valid_to"])
    return {"type": "FeatureCollection",
            "features": [{"type": "Feature", "geometry": r.pop("geometry"), "properties": r} for r in rows]}


@router.get("/v1/zones/active")
def zones_active():
    """Every active zone in the city as a short list: what, where, since when, until when, and a point to look at."""
    with conn() as c:
        rows = c.execute(
            """
            SELECT z.zone_id, z.cause, z.status, z.origin, z.created_at, z.valid_to,
                   ST_Y(ST_PointOnSurface(z.geom)) AS lat, ST_X(ST_PointOnSurface(z.geom)) AS lng,
                   (SELECT a.ir FROM ingest.advisory_ir a WHERE a.ir_id = z.ir_id) AS ir
            FROM geo.zone_of_avoidance z
            WHERE z.city_id = %s AND z.status IN ('ACTIVE','DECAYING') AND z.valid_to > now()
            ORDER BY z.created_at DESC LIMIT 200
            """, (CITY_ID,)).fetchall()
    city = _city()
    return {"city": city["name"], "center": city["center"],
            "zones": [{"zone_id": r["zone_id"], "cause": r["cause"], "status": r["status"], "origin": r["origin"], "created_at": r["created_at"],
                       "valid_to": r["valid_to"], "until": briefmod._clock(r["valid_to"]), "where": briefmod._where(r["ir"], r["zone_id"]),
                       "lat": r["lat"], "lng": r["lng"]} for r in rows]}


@router.get("/v1/reports")
def reports_recent(hours: int = Query(6, ge=1, le=48)):
    """Recent crowd reports for the map: what, where, and whether anyone has confirmed it. No reporter details."""
    with conn() as c:
        rows = c.execute(
            """
            SELECT r.report_id, r.kind, r.outcome, r.created_at, r.zone_id, ST_Y(r.geom) AS lat, ST_X(r.geom) AS lng, z.status AS zone_status
            FROM client.report r LEFT JOIN geo.zone_of_avoidance z USING (zone_id)
            WHERE r.created_at > now() - make_interval(hours => %s) AND r.outcome IN ('PENDING','CONFIRMED')
              AND (z.zone_id IS NULL OR (z.status IN ('ACTIVE','DECAYING','CANDIDATE') AND z.valid_to > now()))
            ORDER BY r.created_at DESC LIMIT 300
            """, (hours,)).fetchall()
    return {"reports": rows}


class ZoneStatusIn(BaseModel):
    status: str = Field(pattern="^(ACTIVE|CANDIDATE|REFUTED|EXPIRED)$")
    reviewed_by: str | None = Field(None, max_length=60)


@router.post("/v1/zones/{zone_id}/status")
def zone_status(zone_id: int, body: ZoneStatusIn, x_admin_token: Annotated[str | None, Header()] = None):
    _admin(x_admin_token)
    with conn() as c:
        if c.execute("SELECT 1 FROM geo.zone_of_avoidance WHERE zone_id = %s", (zone_id,)).fetchone() is None:
            raise HTTPException(404, "zone not found")
        n = zones.set_status(c, zone_id, body.status, body.reviewed_by)
    return {"zone_id": zone_id, "status": body.status, "edges_reprojected": n}


# ---------------------------------------------------------------- road brief

@router.get("/v1/brief")
def get_brief(format: str = Query("json", pattern="^(json|text|email)$")):
    """Today's zones and the team's saved routes. text = WhatsApp-ready, email = email-safe HTML."""
    b = briefmod.build(CITY_ID)
    if format == "text":
        return PlainTextResponse(briefmod.as_text(b))
    if format == "email":
        return HTMLResponse(briefmod.as_email_html(b))
    return b
