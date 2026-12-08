"""Live route pages for subscribers: the notice, tokens, redirects, the alert's buttons and the ROUTE command."""
from app import maps, packs
from app.channels import chat, fanout, telegram, whatsapp

Z1 = {"cause": "Waterlogging", "where": "at Tolichowki Underpass", "until": "9:40 am"}
Z2 = {"cause": "VIP movement", "where": "between A and B", "until": "12:00 pm"}
BASE = "https://d.example.in"
DONE = {"step": "DONE", "data": {"profile": "2W", "windows": "both", "consent_version": chat.CONSENT_VERSION}}


def test_notice_says_why_today_differs():
    assert packs.notice_text([], 0) is None
    assert packs.notice_text([Z1], 6) == "Waterlogging at Tolichowki Underpass, until about 9:40 am. Route A goes round it, about 6 min longer than usual."
    assert packs.notice_text([Z1], 1).endswith("Route A goes round it, in about the usual time.")
    assert packs.notice_text([Z1, Z2], 14) == "2 closures on your usual road, the first until about 9:40 am. Route A goes round them, about 14 min longer than usual."
    assert packs.notice_text([Z1], None).endswith("No way round was found for this vehicle.")


def test_trip_tokens_are_32_lowercase_hex_and_nothing_else():
    assert packs.valid_token("0123456789abcdef0123456789abcdef")
    for bad in ("", None, "0123456789ABCDEF0123456789ABCDEF", "0123456789abcdef0123456789abcde", "0123456789abcdef0123456789abcdef0", "../../etc/passwd", "g" * 32):
        assert not packs.valid_token(bad)
    assert packs.TRIP_PROFILE == {"2W": "2W", "4W": "4W_HATCH", "BOTH": "2W"}


def test_short_links_may_open_this_servers_own_live_route_and_no_one_elses():
    token = "0123456789abcdef0123456789abcdef"
    assert maps.redirect_kind(f"{BASE}/go/{token}", BASE) == "card"
    assert maps.redirect_kind(f"{BASE}/go/{token}", "") is None                     # no public address configured: never
    assert maps.redirect_kind(f"https://evil.example/go/{token}", BASE) is None
    assert maps.redirect_kind(f"{BASE}.evil.example/go/{token}", BASE) is None
    assert maps.redirect_kind(f"{BASE}/console", BASE) is None
    assert maps.redirect_kind(maps.waze_url((17.4, 78.4)), BASE) == "waze"


def _capture(monkeypatch):
    sent = []
    monkeypatch.setattr(telegram, "send", lambda payload, *a, **k: (sent.append(("tg", payload)) or ("1", None)))
    monkeypatch.setattr(whatsapp, "send", lambda payload, *a, **k: (sent.append(("wa", payload)) or ("1", None)))
    monkeypatch.setattr(fanout, "PUBLIC_BASE_URL", BASE)
    monkeypatch.setattr(fanout, "WHATSAPP_ALERT_TEMPLATE", "corridor_alert_v1")
    return sent


def test_alert_opens_the_live_route_first_on_each_channel(monkeypatch):
    sent = _capture(monkeypatch)
    args = ("body text", f"{BASE}/r/maps1", "maps1", ["a", "b", "c", "d", "e"])
    fanout._send("TELEGRAM", "55", *args, True, f"{BASE}/r/waze1", f"{BASE}/r/card1", "card1")
    assert [(r[0]["text"], r[0]["url"]) for r in sent[-1][1]["reply_markup"]["inline_keyboard"]] == [
        ("Open live route", f"{BASE}/r/card1"), ("Open in Google Maps", f"{BASE}/r/maps1"), ("Open in Waze", f"{BASE}/r/waze1")]

    fanout._send("WHATSAPP", "9198", *args, True, f"{BASE}/r/waze1", f"{BASE}/r/card1", "card1")          # inside the 24 h window
    inter = sent[-1][1]["interactive"]
    assert inter["action"]["parameters"] == {"display_text": "Open live route", "url": f"{BASE}/r/card1"}
    assert f"Google Maps: {BASE}/r/maps1" in inter["body"]["text"] and f"Waze: {BASE}/r/waze1" in inter["body"]["text"]

    fanout._send("WHATSAPP", "9198", *args, False, f"{BASE}/r/waze1", f"{BASE}/r/card1", "card1")         # outside it: the template's button
    assert sent[-1][1]["template"]["components"][1]["parameters"] == [{"type": "text", "text": "card1"}]


def test_without_a_public_address_the_maps_link_stays_the_button(monkeypatch):
    sent = _capture(monkeypatch)
    fanout._send("WHATSAPP", "9198", "body", "https://www.google.com/maps/dir/?api=1", "t", ["a"] * 5, True, None, None, None)
    assert sent[-1][1]["interactive"]["action"]["parameters"]["display_text"] == "Open in Google Maps"
    fanout._send("TELEGRAM", "55", "body", "https://www.google.com/maps/dir/?api=1", "t", ["a"] * 5, True, None, None, None)
    assert [r[0]["text"] for r in sent[-1][1]["reply_markup"]["inline_keyboard"]] == ["Open in Google Maps"]


def test_route_command_asks_the_store_for_links_once_set_up():
    for word in ("route", "ROUTES", "map", "Open"):
        s, replies, effects = chat.step(DONE, {"kind": "text", "text": word})
        assert s == DONE and replies == [] and effects == [{"do": "links"}]
    s, replies, effects = chat.step({"step": "HOME", "data": {"profile": "2W"}}, {"kind": "text", "text": "route"})
    assert effects == [] and "once your route is set up" in replies[0]["text"]
    assert "ROUTE" in chat.HELP


# ---------------------------------------------------------------- voice reports: the switch, and how a report was made

def test_the_page_is_told_whether_voice_reports_are_on_and_the_stored_pack_is_left_alone(monkeypatch):
    stored = {"name": "Morning trip", "routes": {}}
    monkeypatch.setattr(packs, "VOICE_REPORTS", True)
    assert packs.for_page(stored) == {"name": "Morning trip", "routes": {}, "voice": True}
    assert "voice" not in stored, "the field is added to what is sent, never to what is kept"
    monkeypatch.setattr(packs, "VOICE_REPORTS", False)
    assert packs.for_page(stored)["voice"] is False


def test_voice_reports_are_off_unless_the_setting_is_exactly_one(monkeypatch):
    import importlib

    from app import config
    try:
        for value, on in ((None, False), ("", False), ("0", False), ("true", False), ("1", True)):
            if value is None:
                monkeypatch.delenv("VOICE_REPORTS", raising=False)
            else:
                monkeypatch.setenv("VOICE_REPORTS", value)
            assert importlib.reload(config).VOICE_REPORTS is on, value
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_the_trip_addresses_carry_the_switch_and_how_a_report_was_made(monkeypatch):
    from contextlib import contextmanager

    from starlette.testclient import TestClient

    from app import main
    from app.channels import reports
    from app.routers import trips

    token = "ab" * 16
    seen = []

    @contextmanager
    def no_db():
        yield type("Conn", (), {"commit": lambda self: None})()

    def create(c, sub_id, kind, lat, lng, **kw):
        seen.append((sub_id, kind, kw))
        return {"ok": True, "road": "Road No 36"}

    monkeypatch.setattr(packs, "trip_get", lambda t, rebuild=False: {"name": "Morning trip", "token": t})
    monkeypatch.setattr(packs, "VOICE_REPORTS", True)
    monkeypatch.setattr(trips, "conn", no_db)
    monkeypatch.setattr(trips, "_trip_or_404", lambda c, t, cached=False: {"sub_id": 7})
    monkeypatch.setattr(reports, "create", create)
    api = TestClient(main.app)                                        # no start-up: nothing here needs the database
    assert api.get(f"/v1/trips/{token}").json() == {"name": "Morning trip", "token": token, "voice": True}
    body = {"kind": "WATER", "lat": 17.44, "lng": 78.39}
    report = f"/v1/trips/{token}/report"
    assert api.post(report, json=body).json()["ok"] is True          # a page saved before voice existed sends no `via`
    assert api.post(report, json={**body, "via": "VOICE"}).status_code == 200
    assert api.post(report, json={**body, "via": "CHAT"}).status_code == 422      # the page cannot claim to be the chat
    assert api.post(report, json={**body, "via": "shout"}).status_code == 422
    assert seen == [(7, "WATER", {"via": "TAP"}), (7, "WATER", {"via": "VOICE"})]
