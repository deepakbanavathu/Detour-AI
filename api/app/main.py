"""Akrid DetourAI API v0.1: dimension-aware routing, places, advisory paste -> zone, console map."""
from __future__ import annotations

import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import auth, profiles
from .config import ADMIN_TOKEN, PUBLIC_BASE_URL, check_secrets
from .db import close_pool, open_pool
from .deps import STATIC, log
from .routers import ROUTERS


@asynccontextmanager
async def lifespan(_: FastAPI):
    # GUARD SEC-P0 S3: a public deployment never starts on a published default secret; checked before the database opens
    weak = check_secrets()
    if weak:
        log.warning("default secrets in use (%s): fine on a machine nobody else can reach, refused once PUBLIC_BASE_URL is set", ", ".join(weak))
    open_pool()
    profiles.load()
    yield
    close_pool()


app = FastAPI(title="Akrid DetourAI API", version="0.1.0", lifespan=lifespan)


app.mount("/static", StaticFiles(directory=STATIC), name="static")


# What may be reached through the public address (PUBLIC_BASE_URL). Everything else, including the console, the brief
# and every admin endpoint, answers 404 there and stays reachable only on the local address.
PUBLIC_PREFIXES = ("/webhooks/", "/r/", "/card/", "/v1/packs/", "/go/", "/v1/trips/")


PUBLIC_PATHS = ("/sw.js", "/app-icon.svg", "/v1/feeds/cifs.json", "/v1/feeds/cifs.xml")


_PUBLIC_HOST = PUBLIC_BASE_URL.split("://", 1)[-1].split("/", 1)[0].lower()


def public_path_allowed(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _hostname(value: str) -> str:
    """A Host value as a bare name: lower case, no port, no trailing dot. '[::1]:8080' -> '[::1]'."""
    h = value.strip().lower()
    if h.startswith("["):                                   # an IPv6 literal keeps its brackets
        return h.split("]", 1)[0] + "]"
    name, sep, port = h.rpartition(":")
    if sep and port.isdigit():
        h = name
    return h.rstrip(".")


def is_public_request(host: str | None, forwarded_host: str | None, public_host: str | None = None) -> bool:
    """Whether a request came in through the public address.

    It did when the Host header or any X-Forwarded-Host value names the public host, whatever port or case it is
    written with. A header the client adds can therefore only narrow what the request reaches, never widen it."""
    public = _hostname(_PUBLIC_HOST if public_host is None else public_host)
    if not public:
        return False
    return any(_hostname(n) == public for n in [host or "", *(forwarded_host or "").split(",")])


OPEN_PATHS = ("/login", "/v1/login", "/v1/logout", "/v1/session", "/healthz")


PAGE_PATHS = ("/", "/console", "/brief", "/waze")


@app.middleware("http")
async def public_surface(request: Request, call_next):
    path = request.url.path
    # GUARD SEC-P0 S2: Host OR any X-Forwarded-Host value decides; reading the forwarded header alone let a forged one unlock /login
    if is_public_request(request.headers.get("host"), request.headers.get("x-forwarded-host")) \
            and not (public_path_allowed(path) and request.method in ("GET", "POST", "HEAD")):
        return PlainTextResponse("Not found", status_code=404)

    # everything that is not public by design needs a signed-in session or the admin token
    if auth.REQUIRE_LOGIN and not public_path_allowed(path) and path not in OPEN_PATHS:
        token = request.headers.get("x-admin-token")
        signed_in = auth.valid(request.cookies.get(auth.COOKIE))
        if not signed_in and not (token and secrets.compare_digest(token, ADMIN_TOKEN)):
            if path in PAGE_PATHS and request.method == "GET":
                return RedirectResponse(f"/login?next={path}", status_code=303)
            return Response('{"detail":"sign in required"}', status_code=401, media_type="application/json")
        if signed_in and not token:                 # a session carries admin rights: present it as the token downstream
            request.scope["headers"] = [*request.scope["headers"], (b"x-admin-token", ADMIN_TOKEN.encode())]
    return await call_next(request)


# Sent with every answer, including the 404 and 401 above (this wraps that middleware): the browser never guesses a
# content type, no other site may put these pages in a frame, and a link out carries the origin only, never a trip path.
BASELINE_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "strict-origin-when-cross-origin"}


@app.middleware("http")
async def baseline_headers(request: Request, call_next):
    res = await call_next(request)
    for k, v in BASELINE_HEADERS.items():
        res.headers.setdefault(k, v)
    return res


app.add_middleware(GZipMiddleware, minimum_size=1024)      # route geometry and the brief compress about five-fold


# every endpoint lives in api/app/routers/, one module per API area; this file is start-up and middleware only
for _router in ROUTERS:
    app.include_router(_router)
