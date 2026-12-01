"""What several routers share: admin check, caller identity, the brakes on public route searches, small parsers."""
from __future__ import annotations

import logging
import secrets
import threading
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

from . import auth
from .config import ADMIN_TOKEN, CITY_ID, PUBLIC_COMPUTE_MAX, PUBLIC_REQS_PER_MIN, PUBLIC_REROUTES_PER_MIN
from .db import conn


STATIC = Path(__file__).parent / "static"


log = logging.getLogger("detour.api")


# ---------------------------------------------------------------- route searches anyone can start

# The pack, status and re-route addresses are open by design and each may run several route searches. Two brakes keep
# them from taking every database connection: a count per route or trip, and a ceiling on how many run at once.
# Both are per server process (estimates in config.py); a rate rule at the tunnel or proxy is the stronger control.
_PUBLIC_RATE = auth.Window(PUBLIC_REQS_PER_MIN, 60)


_REROUTE_RATE = auth.Window(PUBLIC_REROUTES_PER_MIN, 60)


_COMPUTE = threading.BoundedSemaphore(PUBLIC_COMPUTE_MAX)


def _is_admin(token: str | None) -> bool:
    return bool(token) and secrets.compare_digest(token, ADMIN_TOKEN)


@contextmanager
def _public_compute(key: str, token: str | None, reroute: bool = False):
    """Wrap one publicly reachable route search. The admin token (scripts, tests, a signed-in console) is not counted."""
    # GUARD SEC-P0 S4: without these brakes twenty slow public requests hold the whole connection pool
    if _is_admin(token):
        yield
        return
    if not (_REROUTE_RATE if reroute else _PUBLIC_RATE).allow(key):
        raise HTTPException(429, "too many requests for this route; try again in a minute", headers={"Retry-After": "60"})
    if not _COMPUTE.acquire(blocking=False):
        raise HTTPException(429, "busy; try again in a few seconds", headers={"Retry-After": "5"})
    try:
        yield
    finally:
        _COMPUTE.release()


def _latlng(s: str) -> tuple[float, float]:
    try:
        lat, lng = (float(x) for x in s.split(","))
    except ValueError:
        raise HTTPException(400, "expected 'lat,lng'") from None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise HTTPException(400, "coordinate out of range")
    return lat, lng


def _admin(token: str | None) -> None:
    if not token or not secrets.compare_digest(token, ADMIN_TOKEN):
        raise HTTPException(401, "admin token required")


_CITY: dict = {}


def _city() -> dict:
    """The city's name, centre and bounding box, read once."""
    if not _CITY:
        with conn() as c:
            r = c.execute("SELECT name, ST_XMin(bbox) x0, ST_YMin(bbox) y0, ST_XMax(bbox) x1, ST_YMax(bbox) y1 FROM geo.city WHERE city_id = %s", (CITY_ID,)).fetchone()
        _CITY.update(name=r["name"], bbox=(r["x0"], r["y0"], r["x1"], r["y1"]), center={"lat": (r["y0"] + r["y1"]) / 2, "lng": (r["x0"] + r["x1"]) / 2})
    return _CITY


def _avoid(avoid: str | None) -> list[int]:
    return [int(x) for x in (avoid or "").split(",") if x.strip().isdigit()][:20]
