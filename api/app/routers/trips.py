"""A subscriber's own trips, rider corrections, and the short links that open them."""
from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, HTTPException, Header, Query
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from .. import feedback, maps, packs, routing, usage
from ..config import PII_KEY, PUBLIC_BASE_URL
from ..db import conn
from ..deps import STATIC, _admin, _avoid, _public_compute

router = APIRouter()


@router.get("/r/{token}")
def short_link(token: str):
    """Opens the stored navigation link. Only links this server generated can be reached, and only to Google Maps
    directions or Waze's navigation address; the open is recorded against the alert."""
    with conn() as c:
        # where a link leads is stored encrypted (it carries the destination); links made before that still open until they expire
        row = c.execute("SELECT COALESCE(pgp_sym_decrypt(target_enc, %s), target_url) AS target_url FROM client.short_link "
                        "WHERE token = %s AND expires_at > now()", (PII_KEY, token)).fetchone()
        kind = maps.redirect_kind(row["target_url"], PUBLIC_BASE_URL) if row and row["target_url"] else None
        if kind is None:
            raise HTTPException(404, "link not found or expired")
        c.execute("UPDATE client.alert_sent SET opened_at = COALESCE(opened_at, now()), opened_in = COALESCE(opened_in, %s) "
                  "WHERE token = %s OR waze_token = %s OR card_token = %s", (kind, token, token, token))
        c.commit()
    return RedirectResponse(row["target_url"], status_code=302)


class TripReportIn(BaseModel):
    kind: str = Field(pattern="^(WATER|CLOSED|ACCIDENT)$")
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    via: str = Field("TAP", pattern="^(TAP|VOICE)$", description="how the rider made it; a page saved before voice existed sends none")


class TripConfirmIn(BaseModel):
    zone_id: int
    yes: bool


def _trip_or_404(c, token: str, cached: bool = False) -> dict:
    """The trip a token names. cached=True also reads back the stored pack and its edges (only trip events need them)."""
    t = packs._trip(c, token, cached) if packs.valid_token(token) else None
    if t is None:
        raise HTTPException(404, "trip not found")
    return t


@router.get("/go/{token}")
def trip_page(token: str):
    """A subscriber's own live route: guidance, re-routing, reporting. The token in the link is the only key."""
    if not packs.valid_token(token):
        raise HTTPException(404, "trip not found")
    return FileResponse(STATIC / "card.html")


@router.get("/go/{token}/manifest.webmanifest")
def trip_manifest(token: str):
    """Lets the phone add this trip to the home screen and open it full-screen, like an app."""
    if not packs.valid_token(token):
        raise HTTPException(404, "trip not found")
    return Response(json.dumps({
        "name": "DetourAI live route", "short_name": "DetourAI", "start_url": f"/go/{token}", "scope": f"/go/{token}", "display": "standalone",
        "background_color": "#2B2F33", "theme_color": "#2B2F33",
        "icons": [{"src": "/app-icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}]}), media_type="application/manifest+json")


@router.get("/v1/trips/{token}")
def trip_pack(token: str, rebuild: bool = False, x_admin_token: Annotated[str | None, Header()] = None):
    try:
        with _public_compute(f"trip:{token}", x_admin_token):
            return packs.for_page(packs.trip_get(token, rebuild))
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except (ValueError, routing.NoRoute) as e:
        raise HTTPException(409, str(e)) from None


@router.get("/v1/trips/{token}/status")
def trip_status(token: str, x_admin_token: Annotated[str | None, Header()] = None):
    try:
        with _public_compute(f"trip:{token}", x_admin_token):
            return packs.trip_status(token)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@router.post("/v1/trips/{token}/report")
def trip_report(token: str, body: TripReportIn):
    """One tap, or a spoken word, on the live route page: what the person sees, at the phone's position.
    Same rules as REPORT in chat, whichever way it was made."""
    from ..channels import reports
    with conn() as c:
        t = _trip_or_404(c, token)
        res = reports.create(c, t["sub_id"], body.kind, body.lat, body.lng, via=body.via)
        c.commit()
    return {"ok": res["ok"], "reason": res.get("reason"), "merged": res.get("merged", False), "road": res.get("road")}


@router.post("/v1/trips/{token}/confirm")
def trip_confirm(token: str, body: TripConfirmIn):
    """'Still blocked?' answered on the page. Counts only when this trip's corridor passes the zone."""
    from ..channels import reports
    with conn() as c:
        t = _trip_or_404(c, token)
        passes = c.execute(
            "SELECT 1 AS ok FROM client.corridor k JOIN geo.zone_of_avoidance z ON z.zone_id = %s AND k.cells_r9 && z.h3_cover_r9 WHERE k.corr_id = %s",
            (body.zone_id, t["corr_id"])).fetchone()
        if not passes:
            return {"counted": False}
        c.execute("INSERT INTO client.zone_check (sub_id, zone_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (t["sub_id"], body.zone_id))
        res = reports.vote(c, body.zone_id, t["sub_id"], body.yes)
        c.commit()
    return {"counted": res["effect"] != "IGNORED", "status": res["status"]}


# ---------------------------------------------------------------- riders correct the route; a new way from here

class TripFeedbackIn(BaseModel):
    kind: str = Field(pattern="^(BLOCKED|GATE_CLOSED|TOO_NARROW|NO_ENTRY|CHOICE)$")
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


@router.post("/v1/trips/{token}/feedback")
def trip_feedback(token: str, body: TripFeedbackIn):
    """What was wrong with the route, at the phone's position. 'Blocked' also becomes a road report; the rest wait for
    an operator. The answer names the stretch so the person's next route can avoid it at once."""
    from ..channels import reports
    with conn() as c:
        t = _trip_or_404(c, token)
        res = feedback.record(c, t["sub_id"], body.kind, packs.TRIP_PROFILE.get(t["profile"], "2W"), body.lat, body.lng)
        if res["ok"] and body.kind == "BLOCKED":
            reports.create(c, t["sub_id"], "CLOSED", body.lat, body.lng, via="TAP")
            c.commit()
    return res


@router.get("/v1/trips/{token}/reroute")
def trip_reroute(token: str, lat: float = Query(..., ge=-90, le=90), lng: float = Query(..., ge=-180, le=180), avoid: str | None = None,
                 x_admin_token: Annotated[str | None, Header()] = None):
    try:
        with _public_compute(f"trip:{token}", x_admin_token, reroute=True):
            return packs.trip_reroute(token, (lat, lng), _avoid(avoid))
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except (ValueError, routing.NoRoute) as e:
        raise HTTPException(409, str(e)) from None


class CorrectionIn(BaseModel):
    osm_way_id: int
    seg: int
    kind: str = Field(pattern="^(GATE_CLOSED|TOO_NARROW|NO_ENTRY|SKIPPED)$")
    action: str = Field(pattern="^(apply|dismiss)$")
    decide_as: str | None = Field(None, pattern="^(GATE_CLOSED|TOO_NARROW|NO_ENTRY)$", description="for a skipped stretch: what it is")


@router.get("/v1/corrections")
def corrections():
    """What riders say is wrong with the map, grouped by road stretch, with what applying each would do."""
    with conn() as c:
        return {"corrections": feedback.open_corrections(c)}


@router.post("/v1/corrections")
def correction_close(body: CorrectionIn, x_admin_token: Annotated[str | None, Header()] = None):
    _admin(x_admin_token)
    with conn() as c:
        try:
            return feedback.close(c, body.osm_way_id, body.seg, body.kind, body.action, decide_as=body.decide_as)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None


# ---------------------------------------------------------------- what happens on the live route, with consent

class TripEventsIn(BaseModel):
    events: list[dict] = Field(max_length=usage.MAX_BATCH)


@router.post("/v1/trips/{token}/events")
def trip_events(token: str, body: TripEventsIn):
    """Start, switch, leaving the route and arrival, sent by the page only when the rider agreed to share them."""
    with conn() as c:
        t = _trip_or_404(c, token, cached=True)
        return usage.record(c, t, body.events, packs.TRIP_PROFILE.get(t["profile"], "2W"))
