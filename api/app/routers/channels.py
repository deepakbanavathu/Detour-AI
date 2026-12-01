"""Messaging webhooks (WhatsApp, Telegram), channel status and the closure feeds."""
from __future__ import annotations

import json
import secrets
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, Response

from .. import cifs
from ..channels import chat, fanout, sms, telegram, whatsapp
from ..channels import store as chan_store
from ..config import CITY_ID, PUBLIC_BASE_URL, SMS_PROVIDER, TELEGRAM_WEBHOOK_SECRET, WHATSAPP_ALERT_TEMPLATE, WHATSAPP_APP_SECRET, WHATSAPP_VERIFY_TOKEN
from ..db import conn
from ..deps import log

router = APIRouter()


OOPS = chat.text("Something went wrong on our side. Please send that again in a minute.")


# ---------------------------------------------------------------- commuter channel: webhooks and status

@router.get("/webhooks/whatsapp")
def whatsapp_verify(mode: Annotated[str | None, Query(alias="hub.mode")] = None,
                    token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
                    challenge: Annotated[str | None, Query(alias="hub.challenge")] = None):
    """Meta's one-time webhook verification handshake."""
    if WHATSAPP_VERIFY_TOKEN and mode == "subscribe" and token and secrets.compare_digest(token, WHATSAPP_VERIFY_TOKEN):
        return PlainTextResponse(challenge or "")
    raise HTTPException(403, "verification failed")


def _whatsapp_process(payload: dict) -> None:
    msgs, statuses = whatsapp.parse_webhook(payload)
    with conn() as c:
        for st in statuses:
            if st["id"]:
                fanout.update_status(c, st["id"], st["status"], st["error"])
        for m in msgs:
            if not m.get("from") or not m.get("msg_id"):
                continue
            fresh = c.execute("INSERT INTO client.inbound_seen (provider_msg_id) VALUES (%s) ON CONFLICT DO NOTHING RETURNING 1", (m["msg_id"],)).fetchone()
            c.commit()
            if not fresh:
                continue                                   # a redelivery of something already handled
            try:
                replies = chan_store.handle_inbound(c, "WHATSAPP", m["from"], m)
            except Exception:
                c.rollback()
                log.exception("whatsapp inbound failed")
                replies = [OOPS]
            for r in replies:
                whatsapp.send(whatsapp.render(r, m["from"]))


@router.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request):
    raw = await request.body()
    if not whatsapp.verify_signature(raw, request.headers.get("x-hub-signature-256"), WHATSAPP_APP_SECRET):
        raise HTTPException(403, "bad signature")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "not JSON") from None
    await run_in_threadpool(_whatsapp_process, payload)
    return {"ok": True}


@router.post("/webhooks/telegram")
def telegram_webhook(update: Annotated[dict, Body()], x_telegram_bot_api_secret_token: Annotated[str | None, Header()] = None):
    if not TELEGRAM_WEBHOOK_SECRET or not x_telegram_bot_api_secret_token or \
            not secrets.compare_digest(x_telegram_bot_api_secret_token, TELEGRAM_WEBHOOK_SECRET):
        raise HTTPException(403, "bad secret")
    m = telegram.parse_update(update)
    if m is None or m.get("live"):
        return {"ok": True}                                # live-location edits are for the route card, not onboarding
    with conn() as c:
        try:
            replies = chan_store.handle_inbound(c, "TELEGRAM", m["from"], m)
        except Exception:
            c.rollback()
            log.exception("telegram inbound failed")
            replies = [OOPS]
    for r in replies:
        telegram.send(telegram.render(r, m["from"]))
    return {"ok": True}


@router.get("/v1/channels")
def channels():
    """What is switched on, how many people are subscribed, and how the last day's messages fared."""
    with conn() as c:
        subs = c.execute("SELECT channel, count(*) FILTER (WHERE stopped_at IS NULL) AS active, count(*) FILTER (WHERE stopped_at IS NOT NULL) AS stopped "
                         "FROM client.subscriber GROUP BY channel").fetchall()
        box = c.execute("SELECT channel, status, count(*) AS n FROM client.outbox WHERE created_at > now() - INTERVAL '24 hours' GROUP BY channel, status").fetchall()
        opened = c.execute("SELECT count(*) FILTER (WHERE opened_at IS NOT NULL) AS opened, count(*) FILTER (WHERE opened_in = 'waze') AS in_waze, "
                           "count(*) FILTER (WHERE opened_in = 'card') AS in_card, "
                           "count(*) AS sent FROM client.alert_sent WHERE sent_at > now() - INTERVAL '24 hours'").fetchone()
    by = {r["channel"]: {"active": r["active"], "stopped": r["stopped"]} for r in subs}
    day: dict[str, dict[str, int]] = {}
    for r in box:
        day.setdefault(r["channel"], {})[r["status"].lower()] = r["n"]
    return {
        "whatsapp": {"configured": whatsapp.configured(), "template": bool(WHATSAPP_ALERT_TEMPLATE and PUBLIC_BASE_URL), "webhook_secret": bool(WHATSAPP_APP_SECRET),
                     **by.get("WHATSAPP", {"active": 0, "stopped": 0}), "last_24h": day.get("WHATSAPP", {})},
        "telegram": {"configured": telegram.configured(), **by.get("TELEGRAM", {"active": 0, "stopped": 0}), "last_24h": day.get("TELEGRAM", {})},
        "sms": {"provider": SMS_PROVIDER or None, "configured": sms.configured(), "last_24h": day.get("SMS", {})},
        "links": {"short_links": bool(PUBLIC_BASE_URL), "alerts_sent": opened["sent"], "opened": opened["opened"], "opened_in_waze": opened["in_waze"], "opened_live_route": opened["in_card"]},
    }


# ---------------------------------------------------------------- CIFS feed (Waze for Cities format)

@router.get("/v1/feeds/cifs.json")
def cifs_json():
    """Active, confident zones as closures and incidents. A traffic authority registers this URL in the Waze Partner Hub."""
    with conn() as c:
        incidents, _ = cifs.build(c)
    return {"incidents": incidents}


@router.get("/v1/feeds/cifs.xml")
def cifs_xml():
    with conn() as c:
        incidents, _ = cifs.build(c)
    return Response(cifs.to_xml(incidents), media_type="application/xml")


@router.get("/v1/feeds/cifs/preview")
def cifs_preview():
    """What the feed holds and what was left out, with the reason, for the console and for checking before a hand-over."""
    with conn() as c:
        incidents, skipped = cifs.build(c)
        zones_active = c.execute("SELECT count(*) AS n FROM geo.zone_of_avoidance WHERE city_id = %s AND status = 'ACTIVE' AND valid_to > now()", (CITY_ID,)).fetchone()["n"]
    return {"incidents": len(incidents), "closures": sum(1 for i in incidents if i["type"] == "ROAD_CLOSED"), "active_zones": zones_active,
            "min_confidence": cifs.CIFS_MIN_CONFIDENCE, "skipped": skipped, "sample": incidents[:5]}
