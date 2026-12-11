"""Voice notes: the process that hears them.

Run: python -m app.voice_worker        (the compose 'voice' service does this)

The webhook only queues a voice note (client.voice_note) and answers at once. This loop takes the oldest waiting
note, fetches its recording into memory, checks it is a voice note of 30 seconds or less, has it turned into words,
reads the words for one kind of report and a place, and puts what it understood to the person as a question. It never
makes a report: the person's Yes does, in the conversation. The recording is never stored and the words go no further
than the reading; the row keeps how the note ended, in one word. It is a process of its own because the ingestion
worker can be busy for minutes with a network rebuild, and a rider is waiting.

How a note ends (client.voice_note.outcome). Understood: PLACE (asked "report it?"), PICK (two or three places offered),
NO_PLACE, AREA, ROAD, NO_ROAD (each asked for a pin), NOT_THERE, UNKNOWN, MANY (told why nothing is reported). Not
understood: NO_WORDS, TOO_LONG, NOT_A_NOTE, GONE, EXPIRED, OVER_LIMIT, SERVICE_DOWN.

A note is worked on inside one transaction that holds its row locked (FOR UPDATE SKIP LOCKED), so a second copy of
this loop takes the next note, never the same one, and a process that dies mid-note leaves the note waiting.
"""
from __future__ import annotations

import logging
import time

from . import gazetteer
from .channels import chat, reports, speech, store, telegram, voice_note, whatsapp
from .config import PII_KEY, VOICE_NOTES, check_secrets
from .db import close_pool, conn, open_pool

log = logging.getLogger("detour.voice")
TICK_S = 2
IDLE_TICK_S = 30                # with VOICE_NOTES off nothing is queued; look rarely, for notes left from before
BATCH = 50                      # notes dealt with before the loop comes up for air
MAX_TRIES = 3                   # the first try and two more, for a fetch or a service that failed
EXPIRE_AFTER_S = 600            # estimate: a note nobody could hear for ten minutes is answered "too late", not acted on
NOTES_PER_DAY = 10              # per person: a guard on the speech bill, not on reports (those have their own limit)
KEEP_DAYS = 30                  # a finished note's row (when, how long, how it ended; never the words) is kept this long
PURGE_EVERY_S = 3600

NOTE_GONE = chat.text("I could not get that voice note any more. Send it again.")
NOTE_LATE = chat.text("Sorry, I could not listen to your voice note in time. Send it again, or send REPORT to report with the buttons.")
NOTE_LIMIT = chat.text("You have reached today's limit for voice notes. Send REPORT to report with the buttons.")
NOTE_NO_WORDS = chat.text("I could not make out any words in that voice note. Try again somewhere quieter, or send REPORT.")

_TAKE = """
SELECT n.note_id, n.sub_id, n.channel, n.seconds, n.attempts,
       extract(epoch FROM now() - n.created_at) AS age_s,
       pgp_sym_decrypt(n.media_enc, %(key)s) AS media,
       pgp_sym_decrypt(s.channel_id_enc, %(key)s) AS chan_id
FROM client.voice_note n
JOIN client.subscriber s ON s.sub_id = n.sub_id
WHERE n.status = 'QUEUED'
ORDER BY n.created_at
LIMIT 1
FOR UPDATE OF n SKIP LOCKED
"""


def heard(c, note: dict, texts: list[str]) -> tuple[str, list[dict]]:
    """What to do with the words of a note. -> (how it ended, the replies). The words go no further than this call:
    the conversation is given the kind, and each place by the index's own name and point."""
    if not any(t.strip() for t in texts):
        return "NO_WORDS", [NOTE_NO_WORDS]
    u = voice_note.understand(texts, lambda phrase: gazetteer.suggest(c, phrase))
    why, places = u.why, []
    if why in ("PLACE", "PICK"):                                # only a place a report can be put on is offered
        for p in u.places:
            road = reports.road_near(c, p["lat"], p["lng"], voice_note.NAMED_SNAP_M)
            if road:
                places.append({"name": p["name"], "lat": p["lat"], "lng": p["lng"], "road": road["name"]})
        why = "NO_ROAD" if not places else "PLACE" if len(places) == 1 else "PICK"
    if why in ("AREA", "ROAD", "NO_ROAD"):
        places = [{"name": u.places[0]["name"]}]                # named in the question; the pin says where
    replies = store.note_heard(c, note["channel"], note["chan_id"], {"note": note["note_id"], "why": why, "note_kind": u.kind, "places": places})
    return why, replies


def _hear(c, note: dict) -> tuple[str | None, list[dict] | None, float | None]:
    """One try at one note. -> (how it ended, the replies, its measured length); (None, None, None) = worth another try."""
    if note["age_s"] > EXPIRE_AFTER_S:
        return "EXPIRED", [NOTE_LATE], None
    today = c.execute(
        """
        SELECT count(*) AS n FROM client.voice_note
        WHERE sub_id = %s AND note_id <> %s AND created_at > now() - INTERVAL '20 hours'
          AND outcome IS DISTINCT FROM 'OVER_LIMIT' AND outcome IS DISTINCT FROM 'EXPIRED'
        """,
        (note["sub_id"], note["note_id"])).fetchone()["n"]              # the same 20 hours as the report limit; refused notes do not count
    if today >= NOTES_PER_DAY:
        return "OVER_LIMIT", [NOTE_LIMIT], None

    fetch = whatsapp.fetch_media if note["channel"] == "WHATSAPP" else telegram.fetch_file
    data, why = fetch(note["media"], speech.MAX_NOTE_BYTES)
    if why == "TOO_BIG":
        return "TOO_LONG", [chat.NOTE_TOO_LONG], None
    if why == "GONE":
        return "GONE", [NOTE_GONE], None
    if data is None:
        log.warning("voice note %s: fetch failed (%s)", note["note_id"], why)
        return None, None, None
    seconds = speech.ogg_seconds(data)
    if seconds is None:                                         # not the recording a chat app makes: a sound file sent as a note
        return "NOT_A_NOTE", [chat.NOTE_NOT_RECORDED], None
    if seconds > chat.MAX_NOTE_S:
        return "TOO_LONG", [chat.NOTE_TOO_LONG], seconds
    texts, err = speech.transcribe(data)
    del data
    if texts is None:
        log.warning("voice note %s: the speech service failed (%s)", note["note_id"], err)
        return None, None, seconds
    outcome, replies = heard(c, note, texts)
    return outcome, replies, seconds


def _say(note: dict, replies: list[dict]) -> None:
    send, render = (whatsapp.send, whatsapp.render) if note["channel"] == "WHATSAPP" else (telegram.send, telegram.render)
    for reply in replies:
        _, err = send(render(reply, note["chan_id"]))
        if err:
            log.warning("voice note %s: the reply was not sent (%s)", note["note_id"], err)


def hear_one(c) -> str | None:
    """Deal with the oldest waiting note. -> how it ended, 'RETRY' when it stays waiting, None when nothing waits."""
    note = c.execute(_TAKE, {"key": PII_KEY}).fetchone()
    if note is None:
        c.rollback()
        return None
    try:
        outcome, replies, seconds = _hear(c, note)
    except Exception:                                           # a note that breaks the loop counts as a failed try, so it cannot block the queue for ever
        c.rollback()
        log.exception("voice note %s failed", note["note_id"])
        outcome, replies, seconds = None, None, None
    if outcome is None and note["attempts"] + 1 >= MAX_TRIES:
        outcome, replies = "SERVICE_DOWN", [chat.NOTE_CANNOT_LISTEN]
    if outcome is None:
        c.execute("UPDATE client.voice_note SET attempts = attempts + 1 WHERE note_id = %s", (note["note_id"],))
        c.commit()
        return "RETRY"
    c.execute(
        """
        UPDATE client.voice_note
        SET status = 'DONE', outcome = %s, done_at = now(), media_enc = NULL, seconds = COALESCE(%s, seconds),
            attempts = attempts + %s
        WHERE note_id = %s
        """,
        (outcome, None if seconds is None else round(seconds), 1 if outcome == "SERVICE_DOWN" else 0, note["note_id"]))
    c.commit()                                                  # recorded, with the question it opened, before the reply goes: a reply that fails must not make the note be heard twice
    log.info("voice note %s: %s", note["note_id"], outcome)
    _say(note, replies)
    return outcome


def tick(c) -> int:
    """Hear the notes that are waiting. -> how many were dealt with. A note that must be tried again ends the pass,
    so the next try comes a tick later, not at once."""
    done = 0
    while done < BATCH:
        out = hear_one(c)
        if out is None:
            break
        done += 1
        if out == "RETRY":
            break
    return done


def purge(c) -> int:
    """Rows of notes finished more than KEEP_DAYS ago are removed."""
    n = c.execute("DELETE FROM client.voice_note WHERE status = 'DONE' AND done_at < now() - make_interval(days => %s)", (KEEP_DAYS,)).rowcount
    c.commit()
    return n


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    weak = check_secrets()                                      # refuses a public deployment on a published default secret
    if weak:
        log.warning("default secrets in use (%s): fine on a machine nobody else can reach, refused once PUBLIC_BASE_URL is set", ", ".join(weak))
    if not VOICE_NOTES:
        log.info("VOICE_NOTES is off: nothing is queued; looking every %s s for notes left from before", IDLE_TICK_S)
    elif not speech.configured():
        log.warning("VOICE_NOTES is on but SPEECH_PROVIDER names no service this build knows: notes will be answered 'cannot listen'")
    open_pool()
    last_purge = 0.0
    try:
        while True:
            with conn() as c:
                try:
                    tick(c)
                    if time.monotonic() - last_purge > PURGE_EVERY_S:
                        gone = purge(c)
                        if gone:
                            log.info("removed %s finished voice note rows older than %s days", gone, KEEP_DAYS)
                        last_purge = time.monotonic()
                except Exception:
                    c.rollback()
                    log.exception("the voice note pass failed")
            time.sleep(TICK_S if VOICE_NOTES else IDLE_TICK_S)
    finally:
        close_pool()


if __name__ == "__main__":
    main()
