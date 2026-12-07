"""What the public address may reach. Everything else answers 404 there."""
import pytest

from app.main import public_path_allowed


@pytest.mark.parametrize("path", ["/webhooks/whatsapp", "/webhooks/telegram", "/r/abc123", "/card/7", "/sw.js", "/v1/packs/7", "/v1/packs/7/status",
                                  "/v1/feeds/cifs.json", "/v1/feeds/cifs.xml"])
def test_public(path):
    assert public_path_allowed(path)


@pytest.mark.parametrize("path", ["/", "/console", "/brief", "/healthz", "/v1/brief", "/v1/route", "/v1/advisories/paste", "/v1/admin/edges/state", "/v1/sources",
                                  "/v1/review", "/v1/zones", "/v1/team-routes", "/v1/channels", "/v1/feeds/cifs/preview", "/static/console.html", "/docs", "/openapi.json"])
def test_private(path):
    assert not public_path_allowed(path)


# ---------------------------------------------------------------- which requests count as coming through the public address

PUBLIC = "d.example.in"


@pytest.mark.parametrize("host, forwarded", [
    (PUBLIC, None), (PUBLIC.upper(), None), (PUBLIC + ":443", None), (PUBLIC + ".", None),
    (PUBLIC, "127.0.0.1:8080"),                                   # a header the client added must not make it local
    (PUBLIC, "localhost, 10.0.0.1"),
    ("api:8080", PUBLIC), ("api:8080", f"evil.example, {PUBLIC}"), ("api:8080", f"{PUBLIC}, 10.0.0.1"),      # behind a proxy that rewrites Host
])
def test_a_request_naming_the_public_host_anywhere_is_public(host, forwarded):
    from app.main import is_public_request
    assert is_public_request(host, forwarded, PUBLIC)


@pytest.mark.parametrize("host, forwarded, public", [
    ("127.0.0.1:8080", None, PUBLIC), ("localhost:8080", "", PUBLIC), (None, None, PUBLIC), ("[::1]:8080", None, PUBLIC),
    (f"{PUBLIC}.evil.example", None, PUBLIC), (f"evil-{PUBLIC}", None, PUBLIC),
    (PUBLIC, None, ""),                                           # no public address configured: nothing is public
])
def test_other_requests_are_local(host, forwarded, public):
    from app.main import is_public_request
    assert not is_public_request(host, forwarded, public)


@pytest.fixture
def client(monkeypatch):
    """The app as the public address sees it. No database: every request here is answered before one is needed."""
    from starlette.testclient import TestClient

    from app import main
    monkeypatch.setattr(main, "_PUBLIC_HOST", PUBLIC)
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["/v1/session", "/login", "/healthz", "/console", "/v1/route", "/docs"])
def test_a_forged_forwarded_host_does_not_unlock_private_paths(client, path):
    r = client.get(path, headers={"host": PUBLIC, "x-forwarded-host": "127.0.0.1:8080"}, follow_redirects=False)
    assert r.status_code == 404
    assert client.post("/v1/login", json={"password": "x"}, headers={"host": PUBLIC, "x-forwarded-host": "localhost"}).status_code == 404


def test_every_response_carries_the_baseline_headers(client):
    for path, headers in (("/login", {}), ("/v1/session", {"host": PUBLIC}), ("/v1/route", {})):      # a page, a 404 from the public gate, a 401
        h = client.get(path, headers=headers, follow_redirects=False).headers
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
        assert h["referrer-policy"] == "strict-origin-when-cross-origin"


# ---------------------------------------------------------------- route searches anyone can start

def test_rebuilding_a_team_pack_needs_the_admin_token(client):
    assert client.get("/v1/packs/7", params={"rebuild": "true"}, headers={"host": PUBLIC}).status_code == 401
    assert client.get("/v1/packs/7", params={"rebuild": "true"}, headers={"host": PUBLIC, "x-admin-token": "wrong"}).status_code == 401


def test_public_route_requests_are_counted_per_route_and_caller_and_the_admin_is_not_counted(client, monkeypatch):
    from app import auth, deps, main, packs
    monkeypatch.setattr(packs, "status", lambda route_id: {"best": "A"})
    monkeypatch.setattr(deps, "_PUBLIC_RATE", auth.Window(3, 60))
    codes = [client.get("/v1/packs/7/status", headers={"host": PUBLIC}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    assert client.get("/v1/packs/8/status", headers={"host": PUBLIC}).status_code == 200            # another route has its own count
    # route ids can be guessed: one caller using up their allowance must not shut the rest of the team out
    assert client.get("/v1/packs/7/status", headers={"host": PUBLIC, "cf-connecting-ip": "203.0.113.20"}).status_code == 200
    assert client.get("/v1/packs/7/status", headers={"host": PUBLIC, "x-forwarded-for": "203.0.113.21, 10.0.0.1"}).status_code == 200
    assert client.get("/v1/packs/7/status", headers={"host": PUBLIC}).status_code == 429            # the first caller is still waiting
    assert all(client.get("/v1/packs/7/status", headers={"x-admin-token": main.ADMIN_TOKEN}).status_code == 200 for _ in range(5))


def test_public_route_requests_wait_their_turn_when_the_server_is_busy(client, monkeypatch):
    import threading

    from app import deps, packs
    monkeypatch.setattr(packs, "status", lambda route_id: {"best": "A"})
    busy = threading.BoundedSemaphore(1)
    monkeypatch.setattr(deps, "_COMPUTE", busy)
    busy.acquire()                                                # someone else's search holds the only place
    r = client.get("/v1/packs/7/status", headers={"host": PUBLIC})
    assert r.status_code == 429 and r.headers["retry-after"]
    busy.release()
    assert client.get("/v1/packs/7/status", headers={"host": PUBLIC}).status_code == 200
    assert busy.acquire(blocking=False)                           # and the place was given back afterwards


# ---------------------------------------------------------------- the map library is pinned

def test_the_map_library_is_pinned_by_hash_wherever_it_is_loaded():
    import re

    from conftest import STATIC
    for page in ("card.html", "console.html"):
        tags = re.findall(r"<(?:script|link)[^>]*cdnjs\.cloudflare\.com[^>]*>", (STATIC / page).read_text(encoding="utf-8"))
        assert len(tags) == 2, page
        for tag in tags:
            assert re.search(r'integrity="sha512-[A-Za-z0-9+/]{86}=="', tag) and 'crossorigin="anonymous"' in tag, tag
    # copies cached before the hashes existed cannot be checked against them: the cache starts again under a new name
    # (v3 was that name; any later page change bumps it again, so v3 or newer)
    shell = re.search(r'const SHELL = "detour-card-v(\d+)"', (STATIC / "sw.js").read_text(encoding="utf-8"))
    assert shell and int(shell.group(1)) >= 3
