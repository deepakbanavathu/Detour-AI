"""A subscriber's live route against a real database: token, pack, the notice when a zone lands on it, the alert that
opens it, and the ROUTE command. Runs with DETOUR_DB set; creates and removes its own rows."""
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from conftest import forget, long_road, onboard, ridden_stretch

pytestmark = pytest.mark.db
BASE = "https://d.example.test"


def test_trip_page_data_alert_and_route_command(db, monkeypatch):
    c = db
    from app import packs, zones
    from app.channels import fanout, store, telegram

    _, pts = long_road(c)
    assert len(pts) >= 3
    user = "pytest-trip-" + uuid.uuid4().hex[:8]
    made = []
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        trips = c.execute("SELECT label, token FROM client.corridor WHERE sub_id = %s ORDER BY label", (sub,)).fetchall()
        assert [t["label"] for t in trips] == ["home-work", "work-home"]
        assert all(packs.valid_token(t["token"]) for t in trips) and trips[0]["token"] != trips[1]["token"]
        token = trips[0]["token"]

        # the pack: the person's own trip, addressed only by the token
        pack = packs.trip_get(token)
        assert pack["name"] == "Morning trip" and pack["profile"] == "2W" and pack["token"] == token
        assert pack["routes"]["A"]["turns"][0]["text"].startswith("Start on")
        before = pack["notice"]                                         # None on a quiet day; a real city may already have a zone on this road
        assert pack["waze_url"].startswith("https://waze.com/ul?") and pack["maps_url"].startswith("https://www.google.com/maps/")
        assert packs.trip_status(token)["best"] == "A"

        # the stored copy is unreadable without the key, like the pins: the pack and its route lines begin and end at them
        kept = c.execute("SELECT pack, pack_edges FROM client.corridor WHERE token = %s", (token,)).fetchone()
        assert kept["pack"] is None and kept["pack_edges"] is None
        enc = c.execute("SELECT pack_enc, pack_edges_enc, pack_built_at FROM client.corridor WHERE token = %s", (token,)).fetchone()
        assert enc["pack_enc"] and enc["pack_edges_enc"] and enc["pack_built_at"]
        assert b'"routes"' not in bytes(enc["pack_enc"]) and f"{pts[0]['lat']:.4f}".encode() not in bytes(enc["pack_enc"])
        assert packs.trip_get(token)["version"] == pack["version"]       # and the saved copy is what the next open reads back
        for bad in ("0" * 32, "nope", token.upper(), token[:-1]):
            with pytest.raises(LookupError):
                packs.trip_get(bad)

        # a closure lands on the usual road (a stretch the scooter really rides, taken from its usual route):
        # the rebuilt pack says why today differs
        _, usual = ridden_stretch(pts[0], pts[-1], use_zones=False)
        line = c.execute("SELECT ST_AsGeoJSON(geom)::json g FROM net.edge WHERE edge_id = %s", (usual["edge_id"],)).fetchone()["g"]
        now = datetime.now(timezone.utc)
        z = zones.zone_from_geometry(c, line, "CLOSURE", "ROADWORK", 1.0, 0.9, now, now + timedelta(hours=2))
        z.origin = "ADVISORY"
        zid = zones.commit_zone(c, z, None, force_status="ACTIVE")["zone_id"]
        made.append(zid)
        pack2 = packs.trip_get(token, rebuild=True)
        assert pack2["notice"] and pack2["notice"] != before
        assert pack2["notice"].startswith("Road work") or "closures on your usual road" in pack2["notice"]
        assert "Route A goes round" in pack2["notice"] or "No way round" in pack2["notice"]
        assert any(f["properties"]["zone_id"] == zid and f["properties"]["label"] == "Road work" for f in pack2["zones"]["features"])

        # the alert for that zone opens the live route first, with Maps and Waze as choices
        sent = []
        monkeypatch.setattr(fanout, "PUBLIC_BASE_URL", BASE)
        monkeypatch.setattr(telegram, "send", lambda payload, *a, **k: (sent.append(payload) or ("m1", None)))
        monday_8am_ist = datetime(2026, 11, 23, 2, 30, tzinfo=timezone.utc)
        out = fanout.fan_out_zone(c, zid, now=monday_8am_ist)
        assert out["sent"] == 1 and len(sent) == 1
        rows = sent[0]["reply_markup"]["inline_keyboard"]
        assert [r[0]["text"] for r in rows] == ["Open live route", "Open in Google Maps", "Open in Waze"]
        assert all(re.fullmatch(BASE + r"/r/[\w-]{8,}", r[0]["url"]) for r in rows)
        a = c.execute("SELECT token, waze_token, card_token FROM client.alert_sent WHERE sub_id = %s AND zone_id = %s", (sub, zid)).fetchone()
        from app.config import PII_KEY
        link = c.execute("SELECT target_url, pgp_sym_decrypt(target_enc, %s) AS target FROM client.short_link WHERE token = %s", (PII_KEY, a["card_token"])).fetchone()
        assert link["target_url"] is None and link["target"] == f"{BASE}/go/{token}"      # kept encrypted; see the test below
        assert len({a["token"], a["waze_token"], a["card_token"]}) == 3

        # ROUTE in chat hands back both links
        monkeypatch.setattr(store, "PUBLIC_BASE_URL", BASE)
        reply = store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "route"})[0]["text"]
        assert f"Morning: {BASE}/go/{trips[0]['token']}" in reply and f"Evening: {BASE}/go/{trips[1]['token']}" in reply
        assert "Keep these links to yourself" in reply

        # DELETE removes the trip: the link stops working
        store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "DELETE"})
        with pytest.raises(LookupError):
            packs.trip_get(token)
    finally:
        forget(c, [user], made)


def test_alert_links_are_kept_encrypted_open_while_alive_and_are_forgotten_after(db, monkeypatch):
    """Where an alert link leads carries the trip's destination. It is stored encrypted, opens through /r/<token>
    while the link is alive, and is erased once the link has expired."""
    c = db
    from fastapi import HTTPException

    from app import maps
    from app.routers import trips as trip_routes
    from app.channels import fanout
    from app.config import PII_KEY
    monkeypatch.setattr(fanout, "PUBLIC_BASE_URL", BASE)
    monkeypatch.setattr(trip_routes, "PUBLIC_BASE_URL", BASE)
    dest = (17.4126, 78.448)
    targets = [f"{BASE}/go/0123456789abcdef0123456789abcdef", maps.maps_url("2W", dest, []), maps.waze_url(dest)]
    older = "pytest-" + uuid.uuid4().hex[:10]                           # a link made before this change: its target is still readable
    tokens = []
    try:
        for t in targets:
            token, link = fanout._short_link(c, t)
            assert link == f"{BASE}/r/{token}"
            tokens.append(token)
        c.execute("INSERT INTO client.short_link (token, target_url) VALUES (%s, %s)", (older, targets[2]))
        c.commit()

        rows = c.execute("SELECT token, target_url, target_enc, pgp_sym_decrypt(target_enc, %s) AS target FROM client.short_link WHERE token = ANY(%s)", (PII_KEY, tokens)).fetchall()
        assert len(rows) == 3 and all(r["target_url"] is None for r in rows)
        assert all(b"17.41" not in bytes(r["target_enc"]) and b"google" not in bytes(r["target_enc"]) for r in rows)
        assert {r["token"]: r["target"] for r in rows} == dict(zip(tokens, targets, strict=True))

        assert [trip_routes.short_link(t).headers["location"] for t in tokens] == targets          # each still opens where it should
        assert trip_routes.short_link(older).headers["location"] == targets[2]                     # and so does the older kind, until it expires

        c.execute("UPDATE client.short_link SET expires_at = now() - interval '1 minute' WHERE token = ANY(%s)", ([tokens[1], tokens[2], older],))
        c.commit()
        assert fanout.forget_expired_links(c) >= 3
        left = {r["token"]: (r["target_url"], r["target_enc"] is not None) for r in
                c.execute("SELECT token, target_url, target_enc FROM client.short_link WHERE token = ANY(%s)", (tokens + [older],)).fetchall()}
        assert left == {tokens[0]: (None, True), tokens[1]: (None, False), tokens[2]: (None, False), older: (None, False)}
        for gone in (tokens[1], older, "no-such-token"):
            with pytest.raises(HTTPException) as e:
                trip_routes.short_link(gone)
            assert e.value.status_code == 404
        assert fanout.forget_expired_links(c) >= 0                                          # nothing left to erase is not an error
    finally:
        c.rollback()
        c.execute("DELETE FROM client.short_link WHERE token = ANY(%s)", (tokens + [older],))
        c.commit()
