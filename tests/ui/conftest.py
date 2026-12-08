"""Browser fixtures for the page tests. Pages are opened from disk in preview mode, so no API is needed.

Needs:  pip install playwright && playwright install chromium
Offline machines: set DETOUR_UI_VENDOR to a folder holding node_modules (maplibre-gl, @fontsource/overpass);
requests for the CDN copies are then answered from it. Without it the CDN is used.
"""
import json
import os
import re
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
STATIC = Path(__file__).resolve().parents[2] / "api" / "app" / "static"
VENDOR = os.environ.get("DETOUR_UI_VENDOR")
WAIT_MS = int(os.environ.get("DETOUR_UI_WAIT_MS", "30000"))      # how long a test waits for the page; lower it to fail fast while writing tests
FONT_CSS = "".join(
    f"@font-face{{font-family:'Overpass';font-weight:{w};src:url('https://local.fonts/overpass-{w}.woff2') format('woff2');}}" for w in (400, 600, 800))


_INTEGRITY = re.compile(r'\s+integrity="[^"]*"')
WAZE_EMBED = "https://embed.waze.com/"
MAP_TILES = "https://tiles.openfreemap.org/"


def _route(route):
    u = route.request.url
    if VENDOR and u.startswith("file:") and u.split("?", 1)[0].split("#", 1)[0].endswith(".html"):
        # The pages pin the CDN's map library by hash. The vendored copy is the same version but not the same bytes,
        # so offline the page is served without the hash; with the CDN (no DETOUR_UI_VENDOR) the hash is checked.
        name = u.split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[1]
        return route.fulfill(body=_INTEGRITY.sub("", (STATIC / name).read_text(encoding="utf-8")), content_type="text/html; charset=utf-8")
    if u.startswith("file:") and "/v1/" not in u and not u.endswith("/healthz") and not u.endswith("/sw.js"):
        return route.continue_()
    if u.startswith(WAZE_EMBED):
        # Waze's live map is Waze's page, and what it throws (a 400 when it wants a user id) is not ours to test.
        # The tests check the address waze.html gives the frame, so the frame gets an empty page, online or not.
        return route.fulfill(body="<!doctype html><title>Waze stand-in</title>", content_type="text/html")
    if u.startswith(MAP_TILES):
        # The live map style and its tiles are drawn in software here, slow enough on a busy machine that one test ran
        # for minutes. The pages fall back to a plain background, as they already do offline; no test reads the tiles.
        return route.abort()
    if VENDOR:
        nm = Path(VENDOR)
        if "maplibre-gl.min.js" in u:
            return route.fulfill(path=str(nm / "maplibre-gl/dist/maplibre-gl.js"), content_type="application/javascript")
        if "maplibre-gl.min.css" in u:
            return route.fulfill(path=str(nm / "maplibre-gl/dist/maplibre-gl.css"), content_type="text/css")
        if "fonts.googleapis.com" in u:
            return route.fulfill(body=FONT_CSS, content_type="text/css")
        if "local.fonts" in u:
            w = u.rsplit("-", 1)[1].split(".")[0]
            return route.fulfill(path=str(nm / f"@fontsource/overpass/files/overpass-latin-{w}-normal.woff2"), content_type="font/woff2")
        return route.abort()
    if u.startswith("file:"):
        return route.abort()                       # API calls from a file:// page: preview mode
    return route.continue_()


@pytest.fixture(scope="session")
def browser():
    with pw.sync_playwright() as p:
        b = p.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"])
        yield b
        b.close()


# A stand-in for the phone's speech service, put into the page before it loads. The recogniser follows the documented
# events (start, result with alternatives, error, end); a test makes it hear something with __rec.hear("water").
# What the page says aloud is collected in __said, and each time it silences itself is counted in __hushed.
# __rec.stuck = true makes it a recogniser that never reports its end, as a faulty browser might.
# __rec.lateStart = true holds back the start event, as while the phone asks for the microphone; __rec.begin() sends it.
FAKE_SPEECH = """
window.__said = []; window.__hushed = 0;
Object.defineProperty(window, "speechSynthesis", {configurable: true, value: {speak(u) { window.__said.push(u.text); }, cancel() { window.__hushed++; }}});
if (!window.SpeechSynthesisUtterance) window.SpeechSynthesisUtterance = function (t) { this.text = t; };
window.__rec = {started: 0, lang: null, live: null,
  hear(...alts) { const r = this.live; if (!r) throw new Error("not listening");
    const res = alts.map(t => ({transcript: t, confidence: 0.8})); res.isFinal = true;
    if (r.onresult) r.onresult({resultIndex: 0, results: [res]}); r._end(); },
  fail(error) { const r = this.live; if (!r) throw new Error("not listening"); if (r.onerror) r.onerror({error}); r._end(); },
  begin() { const r = this.live; if (!r) throw new Error("not listening"); if (r.onstart) r.onstart(); }};
class FakeRecognition {
  start() { window.__rec.started++; window.__rec.lang = this.lang; window.__rec.live = this; if (this.onstart && !window.__rec.lateStart) this.onstart(); }
  stop() { this._end(); }
  abort() { this._end(); }
  _end() { if (window.__rec.stuck || window.__rec.live !== this) return; window.__rec.live = null; if (this.onend) this.onend(); }
}
window.SpeechRecognition = FakeRecognition; window.webkitSpeechRecognition = undefined;
"""
NO_SPEECH = "window.SpeechRecognition = undefined; window.webkitSpeechRecognition = undefined;"      # a browser with no recogniser
_SPEECH = {"fake": FAKE_SPEECH, "none": NO_SPEECH, None: ""}

TRIP_ORIGIN = "http://trip.test"
TRIP_TOKEN = "0123456789abcdef0123456789abcdef"


def trip_pack(**over) -> dict:
    """A small pack for one subscriber's trip: one route along a straight road, voice reports switched on."""
    line = [[78.3900, 17.4400], [78.3950, 17.4400], [78.4000, 17.4400], [78.4100, 17.4400]]
    pack = {"route_id": 0, "name": "Morning trip", "profile": "2W", "version": "t1", "built_at": "2026-12-08T03:00:00+00:00", "usual_minutes": 9, "best": "A",
            "token": TRIP_TOKEN, "trip": "home-work",
            "from": {"lat": 17.44, "lng": 78.39, "label": "Start"}, "to": {"lat": 17.44, "lng": 78.41, "label": "Destination"},
            "routes": {"A": {"label": "A", "minutes": 9, "km": 2.1, "via": ["Road No 36"], "geometry": {"type": "LineString", "coordinates": line}, "decision_point": None,
                             "turns": [{"at_m": 0, "text": "Start on Road No 36", "road": "Road No 36", "lat": 17.44, "lng": 78.39}, {"at_m": 2120, "text": "Arrive", "road": None}]}},
            "hazards": [], "notice": None, "maps_url": None, "waze_url": None, "zones": {"type": "FeatureCollection", "features": []}, "voice": True}
    pack.update(over)
    return pack


@pytest.fixture
def make_trip_pack():
    return trip_pack


@pytest.fixture
def open_trip(browser):
    """The live route page as a subscriber gets it: served at /go/<token> with its pack, the trip already started.
    page.posts holds every report the page sent; page.report_answer is what the server says back ("offline" drops the call)."""
    made = []

    def _open(pack: dict | None = None, speech: str | None = "fake", width: int = 390, height: int = 800, locale: str = "en-IN", clock: bool = False,
              query: str = "?sim=1&tick=600000"):
        ctx = browser.new_context(viewport={"width": width, "height": height}, locale=locale)
        page = ctx.new_page()
        page.errors, page.posts = [], []
        page.set_default_timeout(WAIT_MS)
        page.report_answer = {"ok": True, "reason": None, "merged": False, "road": "Road No 36"}
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.add_init_script("try { localStorage.setItem('share-events', 'no'); } catch {} " + _SPEECH[speech])
        page.route("**/*", _route)
        html = (STATIC / "card.html").read_text(encoding="utf-8")

        def _trip(route):
            req = route.request
            path = req.url[len(TRIP_ORIGIN):].split("?", 1)[0].split("#", 1)[0]
            if path == f"/go/{TRIP_TOKEN}":
                return route.fulfill(body=_INTEGRITY.sub("", html) if VENDOR else html, content_type="text/html; charset=utf-8")
            if path == f"/v1/trips/{TRIP_TOKEN}":
                return route.fulfill(json=pack or trip_pack())
            if path.endswith("/status"):
                return route.fulfill(json={"best": "A", "stale": False, "hazards": []})
            if path.endswith("/report") and req.method == "POST":
                page.posts.append(json.loads(req.post_data))
                return route.abort() if page.report_answer == "offline" else route.fulfill(json=page.report_answer)
            return route.fulfill(status=404, body="")

        page.route(TRIP_ORIGIN + "/**", _trip)
        if clock:
            page.clock.install()
        page.goto(f"{TRIP_ORIGIN}/go/{TRIP_TOKEN}{query}")
        made.append(ctx)
        return page

    yield _open
    for ctx in made:
        ctx.close()


@pytest.fixture
def open_page(browser):
    pages = []

    def _open(name: str, query: str = "", width: int = 1280, height: int = 800, scheme: str = "light", speech: str | None = None):
        ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, permissions=["clipboard-read", "clipboard-write"])
        page = ctx.new_page()
        page.errors = []
        page.set_default_timeout(WAIT_MS)
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        if speech:
            page.add_init_script(_SPEECH[speech])
        page.route("**/*", _route)
        page.goto(f"file://{STATIC / name}{query}")
        pages.append(ctx)
        return page

    yield _open
    for ctx in pages:
        ctx.close()
