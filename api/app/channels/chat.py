"""The onboarding conversation, as a pure state machine shared by WhatsApp and Telegram.

step(state, msg) -> (state, replies, effects). Replies are channel-neutral; effects are what the caller must do
in the database (subscribe, build corridors, stop, resume, delete). Nothing here touches the network or the database.
"""
from __future__ import annotations

import math

from ..config import VOICE_NOTES

CONSENT_V2, CONSENT_V3 = "2026-11-v2", "2026-12-v3"      # v2 adds the sentence on report pins, v3 the one on voice notes
CONSENT_VERSION = CONSENT_V3 if VOICE_NOTES else CONSENT_V2     # v3 is asked only on a server where voice notes are switched on
AGREED = (CONSENT_V3,) if VOICE_NOTES else (CONSENT_V2, CONSENT_V3)     # with notes off again, a v3 answer still covers reports
MAX_NOTE_S = 30
WINDOWS = {"both": [(420, 600), (1020, 1260)], "am": [(420, 600)], "pm": [(1020, 1260)]}     # minutes of day, IST
MIN_TRIP_M = 300.0

NOTICE = (
    "DetourAI messages you when a road closure or flooding touches your regular route in Hyderabad.\n\n"
    "To do that it keeps your start and end pins, your travel times, your vehicle type and the alerts it sent you. "
    "It does not track where you are. If you send a REPORT, the pin you share for it is kept with the report."
    + (" If you send a voice note, a speech service turns it into words to find the place you name; the recording is not kept."
       if VOICE_NOTES else "") + "\n\n"
    "Reply STOP to end, DELETE to erase everything, SHOW to see what is kept. You must be 18 or older.\n\n"
    "Set up alerts from DetourAI on this chat?")
HELP = ("Send ROUTE for your live route page. REPORT pins water, a closed road or an accident for others. SHOW shows what is kept, STOP pauses alerts, "
        "START resumes, RESET changes your route, DELETE erases everything.")


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def buttons(t: str, options: list[tuple[str, str]]) -> dict:
    assert len(options) <= 3 and all(len(title) <= 20 for _, title in options)
    return {"type": "buttons", "text": t, "buttons": options}


def ask_location(t: str) -> dict:
    return {"type": "ask_location", "text": t}


ASK_VEHICLE = buttons("What do you travel by?", [("veh_2w", "Two-wheeler"), ("veh_4w", "Car"), ("veh_both", "Both")])
ASK_HOME = ask_location("Where does your trip usually start? Share that place as a location pin.")
ASK_WORK = ask_location("And where does it end? Share that place as a location pin.")
ASK_WINDOWS = buttons("When do you travel?", [("win_both", "Morning and evening"), ("win_am", "Morning only"), ("win_pm", "Evening only")])
ASK_CONSENT = buttons(NOTICE, [("consent_yes", "Yes, send alerts"), ("consent_no", "No thanks")])
ASK_REPORT_KIND = buttons("What do you want to report? Send CANCEL to go back.", [("rep_water", "Water on road"), ("rep_closed", "Road closed"), ("rep_accident", "Accident")])
ASK_REPORT_CONSENT = buttons(("Before you go on. " if VOICE_NOTES else "Reports are new. ") +
                             "The pin you share for a report is kept with it, so others on that road can be warned; DELETE erases your link to it. "
                             + ("A voice note you send is turned into words by a speech service to find the place you name; the recording is not kept. "
                                if VOICE_NOTES else "") + "OK to go ahead?", [("rep_ok", "Yes, go ahead"), ("rep_no", "No")])
ASK_REPORT_PIN = ask_location("Share the exact spot as a location pin, once you are stopped safely. Send CANCEL to go back.")
NOTE_TAKEN = text("Got your voice note. One moment.")
NOTE_SEND_AGAIN = text("Thank you. Now send your voice note again.")
NOTE_NOT_RECORDED = text("I can only use a voice note you record in this chat, not a forwarded one or a sound file. "
                         "Record one saying what is wrong and where.")
NOTE_TOO_LONG = text(f"That voice note is longer than {MAX_NOTE_S} seconds. Say what is wrong and where in one short sentence.")
NOTE_CANNOT_LISTEN = text("I cannot listen to voice notes right now. Send REPORT to report with the buttons.")
NOTE_MID_REPORT = text("You are in the middle of a report, so that voice note was not used. Finish the report or send CANCEL, then send the note again.")


def _dist_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    k = math.cos(math.radians(a[0])) * 111320
    return math.hypot((a[1] - b[1]) * k, (a[0] - b[0]) * 110540)


def _word(msg: dict) -> str:
    return (msg.get("text") or "").strip().upper()


def _pick(msg: dict, table: dict[str, str], words: dict[str, str]) -> str | None:
    if msg["kind"] == "button":
        return table.get(msg.get("id", ""))
    w = _word(msg)
    for key, val in words.items():
        if key in w:
            return val
    return None


def describe(data: dict, since: str | None = None) -> str:
    veh = {"2W": "two-wheeler", "4W": "car", "BOTH": "two-wheeler and car"}.get(data.get("profile"), "not set")
    win = {"both": "mornings (7 to 10) and evenings (5 to 9)", "am": "mornings (7 to 10)", "pm": "evenings (5 to 9)"}.get(data.get("windows"), "not set")
    return (f"Kept for this chat: a start pin and an end pin (stored encrypted), vehicle: {veh}, travel times: {win}, "
            f"and the alerts sent to you{' since ' + since if since else ''}. Send DELETE to erase all of it.")


def _setup_hint(step_name: str) -> str:
    """What to do next for someone whose route is not set up, by where they are."""
    return ("Send START to turn alerts back on." if step_name == "STOPPED" else "Say hi to begin." if step_name in ("NEW", "CONSENT")
            else "You are a few answers away.")


def _voice(s: dict, msg: dict) -> tuple[dict, list[dict], list[dict]]:
    """A voice note, by where the conversation is. It is never taken as the answer to a question, and only a finished
    setup with the v3 answer queues it. The caller drops voice notes altogether when VOICE_NOTES is off."""
    st = s["step"]
    if st in ("REPORT_CONSENT", "NOTE_CONSENT"):
        return s, [ASK_REPORT_CONSENT], []
    if st in ("REPORT_KIND", "REPORT_PIN"):
        return s, [NOTE_MID_REPORT, ASK_REPORT_KIND if st == "REPORT_KIND" else ASK_REPORT_PIN], []
    if st != "DONE":
        return s, [text("Finish setting up your route first, then you can send a voice note. " + _setup_hint(st))], []
    if not msg.get("recorded"):
        return s, [NOTE_NOT_RECORDED], []
    if (msg.get("seconds") or 0) > MAX_NOTE_S:
        return s, [NOTE_TOO_LONG], []
    if s["data"].get("consent_version") != CONSENT_V3:           # agreed before voice notes existed: ask once, keep nothing of this note
        s["step"] = "NOTE_CONSENT"
        return s, [ASK_REPORT_CONSENT], []
    return s, [NOTE_TAKEN], [{"do": "voice_note", "media": msg["media"], "seconds": msg.get("seconds"), "msg_id": msg.get("msg_id")}]


def step(state: dict | None, msg: dict) -> tuple[dict, list[dict], list[dict]]:
    s = {"step": "NEW", "data": {}} if not state else {"step": state["step"], "data": dict(state.get("data") or {})}
    w = _word(msg) if msg["kind"] == "text" else ""

    # ---- an answer to "still blocked?" can arrive at any point and never changes where the conversation is
    if msg["kind"] == "button" and (msg.get("id") or "").startswith("zc_"):
        _, yn, zid = (msg["id"].split("_") + ["", ""])[:3]
        if yn in ("y", "n") and zid.isdigit():
            return s, [text("Thanks. That keeps the map right for everyone on that road.")], [{"do": "confirm", "zone": int(zid), "yes": yn == "y"}]
        return s, [], []

    if msg["kind"] == "voice":
        return _voice(s, msg)

    # ---- reporting: two steps, then back to where the person was. NOTE_CONSENT is the same question, reached by a voice note
    if s["step"] in ("REPORT_CONSENT", "NOTE_CONSENT"):
        note = s["step"] == "NOTE_CONSENT"
        choice = _pick(msg, {"rep_ok": "yes", "rep_no": "no"}, {"YES": "yes", "OK": "yes", "NO": "no", "CANCEL": "no"})
        if choice == "yes":
            s["data"]["consent_version"] = CONSENT_VERSION
            s["step"] = "DONE" if note else "REPORT_KIND"
            return s, [NOTE_SEND_AGAIN if note else ASK_REPORT_KIND], [{"do": "consent", "version": CONSENT_VERSION}]
        if choice == "no":
            s["data"].pop("report", None)
            s["step"] = "DONE"
            return s, [text("No voice note was used. Your alerts carry on as before." if note else "No report was made. Your alerts carry on as before.")], []
        if w not in ("STOP", "UNSUBSCRIBE", "DELETE"):
            return s, [ASK_REPORT_CONSENT], []
        s["data"].pop("report", None)
        s["step"] = "DONE"
    if s["step"] in ("REPORT_KIND", "REPORT_PIN"):
        back = (s["data"].get("report") or {}).get("back", "DONE")
        if w in ("CANCEL", "BACK", "NO"):
            s["data"].pop("report", None)
            s["step"] = back
            return s, [text("Nothing was reported.")], []
        if s["step"] == "REPORT_KIND":
            kind = _pick(msg, {"rep_water": "WATER", "rep_closed": "CLOSED", "rep_accident": "ACCIDENT"},
                         {"WATER": "WATER", "FLOOD": "WATER", "CLOSED": "CLOSED", "BLOCK": "CLOSED", "ACCIDENT": "ACCIDENT", "CRASH": "ACCIDENT"})
            if kind is None and w not in ("STOP", "UNSUBSCRIBE", "DELETE"):
                return s, [ASK_REPORT_KIND], []
            if kind:
                s["data"]["report"]["kind"] = kind
                s["step"] = "REPORT_PIN"
                return s, [ASK_REPORT_PIN], []
        elif msg["kind"] == "location":
            kind = s["data"]["report"]["kind"]
            s["data"].pop("report", None)
            s["step"] = back
            return s, [], [{"do": "report", "kind": kind, "lat": msg["lat"], "lng": msg["lng"]}]      # the store writes the reply
        elif w not in ("STOP", "UNSUBSCRIBE", "DELETE"):
            return s, [ASK_REPORT_PIN], []
        s["data"].pop("report", None)                           # STOP or DELETE in the middle of a report: fall through
        s["step"] = back
    if w in ("ROUTE", "ROUTES", "MAP", "OPEN"):
        if s["step"] != "DONE":
            return s, [text("Your live route page is ready once your route is set up. " + _setup_hint(s["step"]))], []
        return s, [], [{"do": "links"}]                           # the store writes the reply: it knows the links
    if w == "REPORT":
        if s["step"] != "DONE":
            return s, [text("Finish setting up your route first, then you can report. " + _setup_hint(s["step"]))], []
        s["data"]["report"] = {"back": "DONE"}
        if s["data"].get("consent_version") not in AGREED:           # agreed before reports (or, with notes on, voice notes) existed: ask once
            s["step"] = "REPORT_CONSENT"
            return s, [ASK_REPORT_CONSENT], []
        s["step"] = "REPORT_KIND"
        return s, [ASK_REPORT_KIND], []

    # ---- commands that work at any point
    if w in ("STOP", "UNSUBSCRIBE", "CANCEL"):
        s["step"] = "STOPPED"
        return s, [text("Alerts are off. Send START to turn them back on, or DELETE to erase your data.")], [{"do": "stop"}]
    if w == "DELETE":
        return {"step": "NEW", "data": {}}, [text("Erased. Nothing about this chat is kept. Say hi if you want alerts again.")], [{"do": "delete"}]
    if w == "SHOW":
        return s, [text(describe(s["data"]) if s["data"] else "Nothing is kept for this chat yet.")], []
    if w == "HELP":
        return s, [text(HELP)], []
    if w == "RESET" and s["step"] in ("DONE", "STOPPED", "HOME", "WORK", "WINDOWS"):
        s = {"step": "VEHICLE", "data": {}}
        return s, [ASK_VEHICLE], [{"do": "clear_corridors"}]
    if w == "START" and s["step"] == "STOPPED":
        if s["data"].get("windows"):
            s["step"] = "DONE"
            return s, [text("Alerts are back on for your route.")], [{"do": "resume"}]
        s = {"step": "CONSENT", "data": {}}
        return s, [ASK_CONSENT], []

    st = s["step"]
    if st in ("NEW", "STOPPED"):
        s["step"] = "CONSENT"
        return s, [ASK_CONSENT], []

    if st == "CONSENT":
        choice = _pick(msg, {"consent_yes": "yes", "consent_no": "no"}, {"YES": "yes", "NO": "no"})
        if choice == "yes":
            s["step"] = "VEHICLE"
            s["data"]["consent_version"] = CONSENT_VERSION
            return s, [ASK_VEHICLE], [{"do": "consent", "version": CONSENT_VERSION}]
        if choice == "no":
            return {"step": "NEW", "data": {}}, [text("No problem. Nothing was saved. Say hi if you change your mind.")], []
        return s, [ASK_CONSENT], []

    if st == "VEHICLE":
        prof = _pick(msg, {"veh_2w": "2W", "veh_4w": "4W", "veh_both": "BOTH"},
                     {"BOTH": "BOTH", "TWO": "2W", "BIKE": "2W", "SCOOT": "2W", "2W": "2W", "CAR": "4W", "4W": "4W"})
        if prof is None:
            return s, [ASK_VEHICLE], []
        s["data"]["profile"] = prof
        s["step"] = "HOME"
        return s, [ASK_HOME], []

    if st == "HOME":
        if msg["kind"] != "location":
            return s, [ask_location("I need a location pin for the start of your trip. Use the button, or attach a Location.")], []
        s["step"] = "WORK"
        return s, [ASK_WORK], [{"do": "hold_home", "lat": msg["lat"], "lng": msg["lng"]}]

    if st == "WORK":
        if msg["kind"] != "location":
            return s, [ask_location("I need a location pin for the end of your trip. Use the button, or attach a Location.")], []
        s["step"] = "WINDOWS"
        return s, [ASK_WINDOWS], [{"do": "hold_work", "lat": msg["lat"], "lng": msg["lng"], "min_trip_m": MIN_TRIP_M}]

    if st == "WINDOWS":
        win = _pick(msg, {"win_both": "both", "win_am": "am", "win_pm": "pm"}, {"BOTH": "both", "MORNING": "am", "EVENING": "pm"})
        if win is None:
            return s, [ASK_WINDOWS], []
        s["data"]["windows"] = win
        s["step"] = "DONE"
        done = text("You are set. I will message you only when a closure or flooding touches your route during your travel times, "
                    "with a link that opens the way round. " + HELP)
        return s, [done], [{"do": "subscribe", "profile": s["data"]["profile"], "windows": WINDOWS[win]}]

    # DONE: anything else gets the short help
    return s, [text("You are set; I only write when your route is affected. " + HELP)], []
