"""Crowd reports against a real database: report, answers, trust, the feed, and the TomTom exclusion.

Runs only when DETOUR_DB points at a database with a road network imported:
  DETOUR_DB=postgresql://detour:detour@127.0.0.1:5432/akrid_detourai python -m pytest -m db tests/integration/test_reports_db.py
It creates three throwaway Telegram subscribers and removes everything it made.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from conftest import long_road, ridden_stretch

pytestmark = pytest.mark.db


def _state(c, zone_id):
    return c.execute("SELECT status, origin, confidence, confirm_yes_w, confirm_no_w FROM geo.zone_of_avoidance WHERE zone_id = %s", (zone_id,)).fetchone()


def _feed_zone_ids(c):
    from app import cifs
    incidents, _ = cifs.build(c)
    return {int(i["id"][2:].split("-")[0]) for i in incidents}, incidents


def test_report_answers_trust_and_feed(db):
    c = db
    from app.channels import reports, store
    from app import zones

    # the two ends of the longest named arterial are the trip; the report is on the road a scooter really takes between
    # them (not on the arterial itself: a two-wheeler may not be allowed on it, and then its trip never comes near)
    _, pts = long_road(c)
    assert len(pts) >= 3, "the test needs a road of at least three segments"
    home, work = pts[0], pts[-1]
    road, spot = ridden_stretch(home, work)
    tag = "pytest-" + uuid.uuid4().hex[:8]
    users = [f"{tag}-{k}" for k in "abc"]
    made_zones = []
    try:
        for u in users:
            for m in ({"kind": "text", "text": "hi"}, {"kind": "button", "id": "consent_yes"}, {"kind": "button", "id": "veh_2w"},
                      {"kind": "location", "lat": home["lat"], "lng": home["lng"]}, {"kind": "location", "lat": work["lat"], "lng": work["lng"]},
                      {"kind": "button", "id": "win_both"}):
                store.handle_inbound(c, "TELEGRAM", u, m)
        sub = {u: store._sub_id(c, "TELEGRAM", store.ident("TELEGRAM", u)) for u in users}
        assert all(sub.values()), "onboarding did not create the subscribers"
        a, b, cc = (sub[u] for u in users)

        # a new reporter's pin becomes an unconfirmed crowd zone on that road, not yet in the feed
        store.handle_inbound(c, "TELEGRAM", users[0], {"kind": "text", "text": "REPORT"})
        store.handle_inbound(c, "TELEGRAM", users[0], {"kind": "button", "id": "rep_water"})
        reply = store.handle_inbound(c, "TELEGRAM", users[0], {"kind": "location", "lat": spot["lat"], "lng": spot["lng"]})
        assert road in reply[0]["text"]
        rep = c.execute("SELECT report_id, zone_id, outcome FROM client.report WHERE sub_id = %s ORDER BY report_id DESC LIMIT 1", (a,)).fetchone()
        zid = rep["zone_id"]
        made_zones.append(zid)
        z = _state(c, zid)
        assert (z["status"], z["origin"]) == ("CANDIDATE", "CROWD") and abs(z["confidence"] - 0.6) < 1e-6
        off = c.execute("SELECT ST_Distance(r.geom::geography, z.geom::geography) d FROM client.report r JOIN geo.zone_of_avoidance z USING (zone_id) WHERE r.report_id = %s",
                        (rep["report_id"],)).fetchone()["d"]
        assert off <= 40
        assert zid not in _feed_zone_ids(c)[0]

        # an answer from someone who was never asked is ignored
        assert reports.vote(c, zid, b, True)["effect"] == "IGNORED" and _state(c, zid)["status"] == "CANDIDATE"

        # the people whose route passes are asked (sending fails without a bot token; the question is still recorded)
        reports.ask(c)
        asked = {r["sub_id"] for r in c.execute("SELECT sub_id FROM client.zone_check WHERE zone_id = %s", (zid,)).fetchall()}
        assert {b, cc} <= asked and a not in asked, "the reporter is not asked about their own report"

        # one unproven yes is not enough; the second activates it and it enters the feed on the right street
        assert reports.vote(c, zid, b, True)["effect"] == "KEEP"
        assert reports.vote(c, zid, cc, True)["effect"] == "ACTIVATE" and _state(c, zid)["status"] == "ACTIVE"
        ids, incidents = _feed_zone_ids(c)
        assert zid in ids
        mine = [i for i in incidents if i["id"].startswith(f"dz{zid}-")]
        assert mine and all(i["street"] == road and i["type"] == "HAZARD" for i in mine)

        # the reporter's trust rises once their report is confirmed
        reports.settle(c)
        assert c.execute("SELECT outcome FROM client.report WHERE report_id = %s", (rep["report_id"],)).fetchone()["outcome"] == "CONFIRMED"
        assert abs(c.execute("SELECT trust FROM client.subscriber WHERE sub_id = %s", (a,)).fetchone()["trust"] - 0.6) < 1e-6

        # changing an answer replaces it; two unproven No do not end it; the proven reporter's No does
        assert reports.vote(c, zid, b, False)["effect"] == "KEEP" and reports.vote(c, zid, cc, False)["effect"] == "KEEP"
        s = _state(c, zid)
        assert abs(s["confirm_yes_w"]) < 1e-6 and abs(s["confirm_no_w"] - 0.6) < 1e-6
        assert reports.vote(c, zid, a, False)["effect"] == "REFUTE" and _state(c, zid)["status"] == "REFUTED"
        assert zid not in _feed_zone_ids(c)[0]

        # a zone built from a licensed traffic feed is routed around but never published
        line = c.execute("SELECT ST_AsGeoJSON(geom)::json g FROM net.edge WHERE name = %s ORDER BY length_m DESC LIMIT 1", (road,)).fetchone()["g"]
        now = datetime.now(timezone.utc)
        tz = zones.zone_from_geometry(c, line, "CLOSURE", "UNKNOWN", 1.0, 0.9, now, now + timedelta(hours=1))
        out = zones.commit_zone(c, tz, None, force_status="ACTIVE")
        made_zones.append(out["zone_id"])
        assert _state(c, out["zone_id"])["origin"] == "FEED" and out["zone_id"] not in _feed_zone_ids(c)[0]
    finally:
        c.rollback()
        for u in users:
            idh = store.ident("TELEGRAM", u)
            c.execute("DELETE FROM client.subscriber WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,))
            c.execute("DELETE FROM client.chat_state WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,))
        c.execute("DELETE FROM client.report WHERE zone_id = ANY(%s)", (made_zones,))
        c.execute("UPDATE geo.zone_of_avoidance SET status = 'EXPIRED' WHERE zone_id = ANY(%s) AND status <> 'REFUTED'", (made_zones,))
        c.execute("SELECT geo.reapply_all_zones()")
        c.commit()


def test_a_report_records_how_it_was_made(db):
    """Chat, a tap on the live route page and a voice report each leave their mark; a caller that says nothing leaves none."""
    import psycopg

    c = db
    from app.channels import reports, store

    _, pts = long_road(c)
    home, work = pts[0], pts[-1]
    _, spot = ridden_stretch(home, work)
    user = "pytest-" + uuid.uuid4().hex[:8] + "-via"
    idh = store.ident("TELEGRAM", user)
    zones_made = []
    try:
        for m in ({"kind": "text", "text": "hi"}, {"kind": "button", "id": "consent_yes"}, {"kind": "button", "id": "veh_2w"},
                  {"kind": "location", "lat": home["lat"], "lng": home["lng"]}, {"kind": "location", "lat": work["lat"], "lng": work["lng"]},
                  {"kind": "button", "id": "win_both"}):
            store.handle_inbound(c, "TELEGRAM", user, m)
        sid = store._sub_id(c, "TELEGRAM", idh)
        assert sid, "onboarding did not create the subscriber"
        for m in ({"kind": "text", "text": "REPORT"}, {"kind": "button", "id": "rep_water"}, {"kind": "location", "lat": spot["lat"], "lng": spot["lng"]}):
            store.handle_inbound(c, "TELEGRAM", user, m)                            # through the chat
        assert reports.create(c, sid, "WATER", spot["lat"], spot["lng"], via="VOICE")["ok"]
        assert reports.create(c, sid, "WATER", spot["lat"], spot["lng"], via="TAP")["ok"]
        assert reports.create(c, sid, "WATER", spot["lat"], spot["lng"])["ok"]
        rows = c.execute("SELECT via, zone_id FROM client.report WHERE sub_id = %s ORDER BY report_id", (sid,)).fetchall()
        zones_made = sorted({r["zone_id"] for r in rows if r["zone_id"]})
        assert [r["via"] for r in rows] == ["CHAT", "VOICE", "TAP", None]
        assert len(zones_made) == 1, "the later three confirm the first; they do not draw new zones"
        c.commit()
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("INSERT INTO client.report (sub_id, kind, geom, via) VALUES (%s, 'WATER', ST_SetSRID(ST_MakePoint(78.4, 17.4), 4326), 'SHOUT')", (sid,))
    finally:
        c.rollback()
        # read back what this person made, so a failure half-way leaves no zone behind for the next test to merge into
        zones_made = [r["zone_id"] for r in c.execute(
            "SELECT DISTINCT r.zone_id FROM client.report r JOIN client.subscriber s USING (sub_id) "
            "WHERE s.channel = 'TELEGRAM' AND s.channel_id_hmac = %s AND r.zone_id IS NOT NULL", (idh,)).fetchall()]
        c.execute("DELETE FROM client.subscriber WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,))
        c.execute("DELETE FROM client.chat_state WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,))
        c.execute("DELETE FROM client.report WHERE zone_id = ANY(%s)", (zones_made,))
        c.execute("UPDATE geo.zone_of_avoidance SET status = 'EXPIRED' WHERE zone_id = ANY(%s) AND status <> 'REFUTED'", (zones_made,))
        c.execute("SELECT geo.reapply_all_zones()")
        c.commit()


def test_only_a_place_named_in_a_voice_note_may_lie_further_than_forty_metres_from_a_road(db):
    """A pin must be on the road: 40 m, for a tap, a spoken word on the page and the chat. A place taken from its name
    in a voice note may be a building's middle, so that one caller alone passes a wider distance."""
    c = db
    from app.channels import reports, store, voice_note

    assert reports.SNAP_M == 40.0 and voice_note.NAMED_SNAP_M > reports.SNAP_M
    _, pts = long_road(c)
    home, work = pts[0], pts[-1]
    # a spot about 100 m to the side of a main road, with no road of any kind nearer than 90 m
    off = c.execute(
        """
        SELECT ST_Y(q.g) AS lat, ST_X(q.g) AS lng, d.m
        FROM (SELECT ST_Project(ST_LineInterpolatePoint(geom, 0.5)::geography, 100, ST_Azimuth(ST_StartPoint(geom), ST_EndPoint(geom)) + pi() / 2)::geometry AS g
              FROM net.edge WHERE length_m > 300 AND highway_rank <= 4 ORDER BY edge_id LIMIT 600) q,
             LATERAL (SELECT min(ST_Distance(e.geom::geography, q.g::geography)) AS m FROM net.edge e WHERE e.geom && ST_Expand(q.g, 0.003)) d
        WHERE d.m BETWEEN 90 AND 140 ORDER BY d.m DESC LIMIT 1
        """).fetchone()
    c.commit()
    if off is None:
        pytest.skip("no spot 90 to 140 m from every road was found beside the first 600 main-road segments")
    user = "pytest-" + uuid.uuid4().hex[:8] + "-snap"
    idh = store.ident("TELEGRAM", user)
    try:
        for m in ({"kind": "text", "text": "hi"}, {"kind": "button", "id": "consent_yes"}, {"kind": "button", "id": "veh_2w"},
                  {"kind": "location", "lat": home["lat"], "lng": home["lng"]}, {"kind": "location", "lat": work["lat"], "lng": work["lng"]},
                  {"kind": "button", "id": "win_both"}):
            store.handle_inbound(c, "TELEGRAM", user, m)
        sid = store._sub_id(c, "TELEGRAM", idh)
        assert sid, "onboarding did not create the subscriber"

        for via in ("TAP", "VOICE", "CHAT", None):
            assert reports.create(c, sid, "WATER", off["lat"], off["lng"], via=via) == {"ok": False, "reason": "no_road"}, via
        for m in ({"kind": "text", "text": "REPORT"}, {"kind": "button", "id": "rep_water"}):
            store.handle_inbound(c, "TELEGRAM", user, m)
        replies = store.handle_inbound(c, "TELEGRAM", user, {"kind": "location", "lat": off["lat"], "lng": off["lng"]})      # the same spot as a pin in the chat
        assert replies[0]["text"].startswith("That pin is not on a road I know.")
        assert c.execute("SELECT count(*) AS n FROM client.report WHERE sub_id = %s", (sid,)).fetchone()["n"] == 0

        state, extra = store.apply(c, "TELEGRAM", user, idh, {"step": "DONE", "data": {}},
                                   [{"do": "report", "kind": "WATER", "lat": off["lat"], "lng": off["lng"], "via": "NOTE"}])      # the person's Yes to a voice note
        assert "Noted on " in extra[0]["text"] or "matches a report already on " in extra[0]["text"]
        (row,) = c.execute(
            """
            SELECT r.via, ST_Distance(r.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) AS moved_m,
                   (SELECT min(ST_Distance(e.geom::geography, r.geom::geography)) FROM net.edge e WHERE e.geom && ST_Expand(r.geom, 0.001)) AS road_m
            FROM client.report r WHERE r.sub_id = %s
            """, (off["lng"], off["lat"], sid)).fetchall()
        assert row["via"] == "NOTE" and row["road_m"] < 1.0 and reports.SNAP_M < row["moved_m"] <= voice_note.NAMED_SNAP_M
        c.commit()
    finally:
        c.rollback()
        zones_made = [r["zone_id"] for r in c.execute(
            "SELECT DISTINCT r.zone_id FROM client.report r JOIN client.subscriber s USING (sub_id) "
            "WHERE s.channel = 'TELEGRAM' AND s.channel_id_hmac = %s AND r.zone_id IS NOT NULL", (idh,)).fetchall()]
        c.execute("DELETE FROM client.subscriber WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,))
        c.execute("DELETE FROM client.chat_state WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,))
        c.execute("DELETE FROM client.report WHERE zone_id = ANY(%s)", (zones_made,))
        c.execute("UPDATE geo.zone_of_avoidance SET status = 'EXPIRED' WHERE zone_id = ANY(%s) AND status <> 'REFUTED'", (zones_made,))
        c.execute("SELECT geo.reapply_all_zones()")
        c.commit()
