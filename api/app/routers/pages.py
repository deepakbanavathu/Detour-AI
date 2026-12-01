"""The pages, sign-in and health: console, brief, route card, login and session, service worker, icon."""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import auth, profiles, routing
from ..db import conn
from ..deps import STATIC

router = APIRouter()


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@router.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@router.get("/v1/session")
def session(request: Request):
    return {"signed_in": auth.valid(request.cookies.get(auth.COOKIE)), "login_required": auth.REQUIRE_LOGIN,
            "default_password": auth.uses_default_password()}


@router.post("/v1/login")
def login(body: LoginIn, request: Request):
    who = request.client.host if request.client else "?"
    if auth.locked_out(who):
        raise HTTPException(429, "too many attempts; wait five minutes")
    if not auth.password_ok(body.password):
        auth.record_failure(who)
        raise HTTPException(401, "wrong password")
    auth.clear_failures(who)
    res = Response('{"signed_in":true}', media_type="application/json")
    res.set_cookie(auth.COOKIE, auth.issue(), max_age=auth.SESSION_HOURS * 3600, httponly=True, samesite="strict",
                   secure=request.url.scheme == "https", path="/")
    return res


@router.post("/v1/logout")
def logout():
    res = Response('{"signed_in":false}', media_type="application/json")
    res.delete_cookie(auth.COOKIE, path="/")
    return res


# ---------------------------------------------------------------- console and health

@router.get("/")
@router.get("/console")
def console():
    return FileResponse(STATIC / "console.html")


@router.get("/brief")
def brief_page():
    return FileResponse(STATIC / "brief.html")


@router.get("/card/{route_id}")
def card_page(route_id: int):
    """The offline route card for one saved team route."""
    return FileResponse(STATIC / "card.html")


@router.get("/sw.js")
def service_worker():
    # served from the root so it can control /card/*; never cached by the browser's HTTP cache
    return Response((STATIC / "sw.js").read_text(), media_type="application/javascript",
                    headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


_COUNTS: dict = {"at": 0.0, "edges": 0, "gazetteer": 0}


@router.get("/healthz")
def healthz():
    with conn() as c:
        if time.monotonic() - _COUNTS["at"] > 300 or not _COUNTS["edges"]:      # the two big tables change only on import
            _COUNTS.update(at=time.monotonic(),
                           edges=c.execute("SELECT count(*) AS n FROM net.edge").fetchone()["n"],
                           gazetteer=c.execute("SELECT count(*) AS n FROM geo.gazetteer").fetchone()["n"])
        n, g = _COUNTS["edges"], _COUNTS["gazetteer"]
        z = c.execute("SELECT count(*) AS n FROM geo.zone_of_avoidance WHERE status IN ('ACTIVE','DECAYING') AND valid_to > now()").fetchone()["n"]
        r = c.execute("SELECT count(*) AS n FROM ingest.review WHERE status = 'OPEN'").fetchone()["n"]
    return {"ok": True, "edges": n, "gazetteer": g, "active_zones": z, "open_reviews": r, "profiles": profiles.codes(),
            "route_cache": dict(routing.CACHE_STATS)}


@router.get("/waze")
def waze_page():
    """Waze's own Live Map beside the list of DetourAI zones, for timing who showed a closure first."""
    return FileResponse(STATIC / "waze.html")


# ---------------------------------------------------------------- the home-screen icon

ICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="96" fill="#F2B705"/>'
            '<path d="M120 400V272a88 88 0 0 1 88-88h112v-72l112 112-112 112v-72H208a8 8 0 0 0-8 8v128z" fill="#1E1A05"/></svg>')


@router.get("/app-icon.svg")
def app_icon():
    return Response(ICON_SVG, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})
