"""Telegram Bot API: update parsing, message payloads, sending. Free, and the bot can only write to people who started it."""
from __future__ import annotations

import httpx

from ..config import TELEGRAM_BOT_TOKEN
from .speech import download


def configured() -> bool:
    return bool(TELEGRAM_BOT_TOKEN)


def parse_update(u: dict) -> dict | None:
    """-> {'from': chat id, 'kind': text|button|location|voice, ...} or None for updates we ignore."""
    if "callback_query" in u:
        q = u["callback_query"]
        chat = ((q.get("message") or {}).get("chat") or {}).get("id")
        return {"from": str(chat), "kind": "button", "id": q.get("data", ""), "callback_id": q.get("id")} if chat else None
    m = u.get("message") or u.get("edited_message")
    if not m or "chat" not in m:
        return None
    base = {"from": str(m["chat"]["id"])}
    if "location" in m:
        return {**base, "kind": "location", "lat": float(m["location"]["latitude"]), "lng": float(m["location"]["longitude"]),
                "live": "edited_message" in u or "live_period" in m["location"]}
    if "voice" in m or "audio" in m:                           # "voice" is a note recorded in the chat; "audio" is a music or sound file
        a = m.get("voice") or m.get("audio") or {}
        if not a.get("file_id"):
            return None
        return {**base, "kind": "voice", "msg_id": str(m.get("message_id", "")), "media": a["file_id"], "seconds": a.get("duration"),
                "recorded": "voice" in m and "forward_origin" not in m and "forward_date" not in m}
    if "text" in m:
        t = m["text"].strip()
        return {**base, "kind": "text", "text": "hi" if t.startswith("/start") else t.lstrip("/")}
    return None


def fetch_file(file_id: str, max_bytes: int, timeout: float = 15.0) -> tuple[bytes | None, str | None]:
    """A file into memory, by its id. getFile gives a path that works for at least an hour; the path gives the file.
    A path that has run out is asked for again, once.
    -> (bytes, None), or (None, why): GONE, TOO_BIG, or something worth another try ('HTTP 502', 'ReadTimeout')."""
    if not configured():
        return None, "Telegram is not configured"
    try:
        with httpx.Client(timeout=timeout) as cl:
            for _ in (1, 2):
                r = cl.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getFile", params={"file_id": file_id})
                if r.status_code == 400:
                    return None, "GONE"
                body = r.json() if r.status_code == 200 else {}
                path = (body.get("result") or {}).get("file_path")
                if not body.get("ok") or not path:
                    return None, f"HTTP {r.status_code}"
                if int(body["result"].get("file_size") or 0) > max_bytes:
                    return None, "TOO_BIG"
                data, why = download(cl, f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{path}", {}, max_bytes)
                if why != "EXPIRED":
                    return data, why
        return None, "GONE"
    except (httpx.HTTPError, ValueError) as e:
        return None, type(e).__name__                          # the name only: these addresses hold the bot token


def render(reply: dict, chat_id: str) -> dict:
    p: dict = {"chat_id": chat_id, "text": reply["text"][:4096], "disable_web_page_preview": True}
    if reply["type"] == "buttons":
        p["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": i}] for i, t in reply["buttons"]]}
    elif reply["type"] == "ask_location":
        p["reply_markup"] = {"keyboard": [[{"text": "Share a location", "request_location": True}]], "resize_keyboard": True, "one_time_keyboard": True}
    else:
        p["reply_markup"] = {"remove_keyboard": True}
    return p


def link_message(chat_id: str, body: str, button: str, url: str) -> dict:
    return {"chat_id": chat_id, "text": body[:4096], "disable_web_page_preview": True,
            "reply_markup": {"inline_keyboard": [[{"text": button, "url": url}]]}}


def send(payload: dict, method: str = "sendMessage", timeout: float = 15.0) -> tuple[str | None, str | None]:
    if not configured():
        return None, "Telegram is not configured"
    try:
        r = httpx.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}", json=payload, timeout=timeout)
        body = r.json()
        if not body.get("ok"):
            return None, str(body.get("description") or f"HTTP {r.status_code}")[:300]
        res = body.get("result")
        return (str(res.get("message_id")) if isinstance(res, dict) else "ok"), None
    except (httpx.HTTPError, ValueError) as e:
        return None, str(e)[:300]
