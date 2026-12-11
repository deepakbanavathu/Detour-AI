"""Voice notes in the chat against a real database: the queued row, the switch, a redelivery, the one-time question
and DELETE; the loop that hears a queued note, with stand-ins for the fetch and the speech service; the question it
asks and the report the person's Yes makes, on the real place index and road network; and what a note says, read
against the real place index and held to a recorded floor (tests/data/voice_note_baseline.json; raise it
with `python scripts/voice_note_score.py --write-baseline` when the reading gets better).

Runs only when DETOUR_DB points at a database with a road network imported and migrations 025 and 026 applied:
  DETOUR_DB=postgresql://detour:detour@127.0.0.1:5432/akrid_detourai python -m pytest -m db tests/integration/test_voice_note_db.py
It creates throwaway Telegram subscribers and removes everything it made, reports and their zones included. The floor
tests only read.
"""
import importlib
import json
import struct
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import forget, long_road, onboard, ridden_stretch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import voice_note_score as vs  # noqa: E402

pytestmark = pytest.mark.db

MEDIA = "AwACAgUAAxkBAAIB-pytest-media"


def note(msg_id: str, media: str = MEDIA, seconds: int | None = 6) -> dict:
    return {"kind": "voice", "msg_id": msg_id, "media": media, "seconds": seconds, "recorded": True}


def rows(c, sub: int) -> list[dict]:
    return c.execute("SELECT * FROM client.voice_note WHERE sub_id = %s ORDER BY note_id", (sub,)).fetchall()


@pytest.fixture
def switch(monkeypatch):
    """switch(True) is a server started with VOICE_NOTES=1 and something set up to listen; switch(False) is today's.
    The conversation's wording and consent version are fixed when it starts, so the module is loaded again each time."""
    from app import config
    from app.channels import chat, store

    def to(on: bool, provider: str = "log") -> None:
        monkeypatch.setenv("VOICE_NOTES", "1" if on else "")
        importlib.reload(config)
        importlib.reload(chat)
        monkeypatch.setattr(store, "VOICE_NOTES", on)
        monkeypatch.setattr(store, "SPEECH_PROVIDER", provider if on else "")
        monkeypatch.setattr(store, "NOTE_WAIT_S", 10 ** 9)        # a note left waiting by someone else in this database is not this test's subject

    yield to
    monkeypatch.undo()
    importlib.reload(config)
    importlib.reload(chat)


def test_a_note_is_queued_once_with_its_id_unreadable_and_goes_with_delete(db, switch):
    c = db
    from app.channels import chat, store
    from app.config import PII_KEY

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        assert c.execute("SELECT consent_text_version AS v FROM client.subscriber WHERE sub_id = %s", (sub,)).fetchone()["v"] == "2026-12-v3"

        assert store.handle_inbound(c, "TELEGRAM", user, note("412")) == [chat.NOTE_TAKEN]
        (row,) = rows(c, sub)
        assert (row["channel"], row["status"], row["seconds"], row["attempts"], row["outcome"], row["done_at"]) == ("TELEGRAM", "QUEUED", 6, 0, None, None)
        # the provider's id for the recording can be read back with the key and is nowhere in the clear
        assert c.execute("SELECT pgp_sym_decrypt(media_enc, %s) AS m FROM client.voice_note WHERE note_id = %s", (PII_KEY, row["note_id"])).fetchone()["m"] == MEDIA
        everything = c.execute("SELECT row_to_json(n)::text AS j FROM client.voice_note n WHERE note_id = %s", (row["note_id"],)).fetchone()["j"]
        state = c.execute("SELECT step, data::text AS d FROM client.chat_state WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s",
                          (store.ident("TELEGRAM", user),)).fetchone()
        assert MEDIA not in everything and MEDIA.encode() not in bytes(row["media_enc"]) and b"412" not in bytes(row["msg_key"])
        assert state["step"] == "DONE" and MEDIA not in state["d"]

        # the provider sends the same note again: no second row and no second answer
        assert store.handle_inbound(c, "TELEGRAM", user, note("412")) == []
        assert len(rows(c, sub)) == 1
        # another note, and one whose length the provider did not state
        assert store.handle_inbound(c, "TELEGRAM", user, note("413", media=MEDIA + "-2", seconds=None)) == [chat.NOTE_TAKEN]
        assert [r["seconds"] for r in rows(c, sub)] == [6, None]

        # refused in words, nothing queued
        assert store.handle_inbound(c, "TELEGRAM", user, {**note("414"), "recorded": False}) == [chat.NOTE_NOT_RECORDED]
        assert store.handle_inbound(c, "TELEGRAM", user, note("415", seconds=31)) == [chat.NOTE_TOO_LONG]
        assert len(rows(c, sub)) == 2

        # DELETE while notes wait: the rows go with the subscriber
        reply = store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "DELETE"})
        assert "Erased" in reply[0]["text"] and rows(c, sub) == []
        assert c.execute("SELECT count(*) AS n FROM client.voice_note v WHERE NOT EXISTS (SELECT 1 FROM client.subscriber s WHERE s.sub_id = v.sub_id)").fetchone()["n"] == 0
    finally:
        forget(c, [user], [])


def test_with_the_switch_off_a_note_changes_nothing(db, switch):
    c = db
    from app.channels import store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(False)
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        idh = store.ident("TELEGRAM", user)
        before = c.execute("SELECT step, data::text AS d, updated_at FROM client.chat_state WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,)).fetchone()
        assert store.handle_inbound(c, "TELEGRAM", user, note("500")) == []
        c.commit()
        after = c.execute("SELECT step, data::text AS d, updated_at FROM client.chat_state WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (idh,)).fetchone()
        assert after == before and rows(c, sub) == []
    finally:
        forget(c, [user], [])


def test_with_nothing_set_up_to_listen_the_person_is_told_and_nothing_is_queued(db, switch):
    c = db
    from app.channels import chat, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True, provider="")
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        assert store.handle_inbound(c, "TELEGRAM", user, note("600")) == [chat.NOTE_CANNOT_LISTEN]
        assert "REPORT" in chat.NOTE_CANNOT_LISTEN["text"] and rows(c, sub) == []
    finally:
        forget(c, [user], [])


def test_a_person_who_agreed_before_voice_notes_answers_once_then_the_note_is_queued(db, switch):
    c = db
    from app.channels import chat, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(False)
    try:
        sub = onboard(c, user, pts[0], pts[-1])                                   # signed up while notes were off
        version = "SELECT consent_text_version AS v FROM client.subscriber WHERE sub_id = %s"
        assert c.execute(version, (sub,)).fetchone()["v"] == "2026-11-v2"

        switch(True)
        assert store.handle_inbound(c, "TELEGRAM", user, note("700")) == [chat.ASK_REPORT_CONSENT]
        assert rows(c, sub) == [] and c.execute(version, (sub,)).fetchone()["v"] == "2026-11-v2"
        assert store.handle_inbound(c, "TELEGRAM", user, {"kind": "button", "id": "rep_ok"}) == [chat.NOTE_SEND_AGAIN]
        assert rows(c, sub) == [] and c.execute(version, (sub,)).fetchone()["v"] == "2026-12-v3"
        assert store.handle_inbound(c, "TELEGRAM", user, note("701")) == [chat.NOTE_TAKEN]
        assert len(rows(c, sub)) == 1
    finally:
        forget(c, [user], [])


# ---------------------------------------------------------------- the loop that hears a queued note (app.voice_worker)
# The provider's file fetch, the speech service and the send are stand-ins; the queue, the locking and the rows are real.

SOUND = b"pytest-sound-of-a-voice"
WORDS = "pytest words nobody may keep"


def ogg(seconds: float, body: bytes = b"") -> bytes:
    """The smallest thing that reads as an Ogg/Opus recording of this length."""
    return b"OggS" + b"\x00\x04" + struct.pack("<q", int(seconds * 48000)) + b"\x00" * 13 + body


@pytest.fixture
def stand(db, monkeypatch):
    """Stand-ins with what each was asked. .audio is what the fetch gives (or an exception to raise), .words the service."""
    from app.channels import speech, telegram
    waiting = db.execute("SELECT count(*) AS n FROM client.voice_note WHERE status = 'QUEUED'").fetchone()["n"]
    db.rollback()
    if waiting:
        pytest.skip("other voice notes are waiting in this database; the loop would take them")
    box = SimpleNamespace(fetched=[], heard=[], sent=[], audio=(ogg(7, SOUND), None), words=(["Water on the road here.", WORDS], None))

    def fetch(media, max_bytes):
        box.fetched.append(media)
        if isinstance(box.audio, Exception):
            raise box.audio
        return box.audio

    def transcribe(data):
        box.heard.append(data)
        return box.words

    def send(payload):
        box.sent.append(payload)
        return "1", None

    monkeypatch.setattr(telegram, "fetch_file", fetch)
    monkeypatch.setattr(speech, "transcribe", transcribe)
    monkeypatch.setattr(telegram, "send", send)
    return box


@pytest.fixture
def no_files(monkeypatch):
    """Opening any file for writing fails: a recording is held in memory only."""
    import builtins
    import io
    import os
    real_open, real_os_open = builtins.open, os.open

    def guarded(file, mode="r", *a, **k):
        assert not set(mode) & set("wax+"), f"a file was opened for writing: {file}"
        return real_open(file, mode, *a, **k)

    def guarded_os(path, flags, *a, **k):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT), f"a file was opened for writing: {path}"
        return real_os_open(path, flags, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)
    monkeypatch.setattr(io, "open", guarded)                      # pathlib and tempfile reach files through these two
    monkeypatch.setattr(os, "open", guarded_os)


def put(c, sub: int, status: str = "DONE", outcome: str | None = "NO_PLACE", made_s_ago: int = 0, done_s_ago: int | None = 0) -> int:
    """A voice note row written directly, as if it had come and ended some time ago."""
    r = c.execute(
        """
        INSERT INTO client.voice_note (sub_id, channel, msg_key, status, outcome, created_at, done_at)
        VALUES (%s, 'TELEGRAM', %s, %s, %s, now() - make_interval(secs => %s), now() - make_interval(secs => %s))
        RETURNING note_id
        """,
        (sub, uuid.uuid4().bytes, status, outcome, made_s_ago, done_s_ago)).fetchone()["note_id"]
    c.commit()
    return r


def one(c, note_id: int) -> dict:
    r = c.execute("SELECT * FROM client.voice_note WHERE note_id = %s", (note_id,)).fetchone()
    c.commit()
    return r


def test_a_queued_note_is_heard_answered_and_nothing_of_it_is_kept(db, switch, stand, no_files):
    c = db
    from app import voice_worker
    from app.channels import store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        store.handle_inbound(c, "TELEGRAM", user, note("800", seconds=None))
        (row,) = rows(c, sub)

        assert voice_worker.hear_one(c) == "NO_PLACE"                                         # heard: a kind, and no place in "here"
        after = one(c, row["note_id"])
        assert (after["status"], after["outcome"], after["media_enc"], after["seconds"], after["attempts"]) == ("DONE", "NO_PLACE", None, 7, 0)
        assert after["done_at"] is not None
        assert stand.fetched == [MEDIA] and stand.heard == [ogg(7, SOUND)]                    # fetched by the id that was stored encrypted
        assert stand.sent == [{"chat_id": user, "text": "Water on the road, but I did not catch where. Share the exact spot as a location pin, once you are stopped safely. Send CANCEL to go back.",
                               "disable_web_page_preview": True,
                               "reply_markup": {"keyboard": [[{"text": "Share a location", "request_location": True}]], "resize_keyboard": True, "one_time_keyboard": True}}]

        # neither the sound nor the words are anywhere in what is kept about this person
        kept = c.execute(
            """
            SELECT (SELECT string_agg(row_to_json(n)::text, ' ') FROM client.voice_note n WHERE n.sub_id = %(sub)s)
                || (SELECT row_to_json(s)::text FROM client.subscriber s WHERE s.sub_id = %(sub)s)
                || (SELECT row_to_json(t)::text FROM client.chat_state t WHERE t.channel = 'TELEGRAM' AND t.channel_id_hmac = %(idh)s) AS j
            """, {"sub": sub, "idh": store.ident("TELEGRAM", user)}).fetchone()["j"]
        assert kept and "note_id" in kept and "consent_text_version" in kept and '"step"' in kept      # all three rows were read
        for trace in (SOUND.decode(), SOUND.hex(), WORDS, WORDS.encode().hex(), "on the road here", MEDIA):
            assert trace not in kept
        assert '"step":"NOTE_PIN"' in kept.replace(" ", "") and '"kind":"WATER"' in kept.replace(" ", "")      # what is held until the answer: the kind

        assert voice_worker.hear_one(c) is None and voice_worker.tick(c) == 0                # nothing waits; nothing is heard twice
        assert len(stand.heard) == 1 and len(stand.sent) == 1
    finally:
        forget(c, [user], [])


def test_a_recording_that_cannot_be_used_ends_in_its_own_words_and_is_never_sent_to_the_service(db, switch, stand):
    c = db
    from app import voice_worker
    from app.channels import chat, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        cases = [((ogg(31), None), "TOO_LONG", chat.NOTE_TOO_LONG, 31),                      # WhatsApp states no length: it is measured here
                 ((ogg(30), None), "NO_PLACE", chat.note_question("NOTE_PIN", {"kind": "WATER", "why": "NO_PLACE"}), 30),
                 ((b"ID3\x04\x00" + b"x" * 80, None), "NOT_A_NOTE", chat.NOTE_NOT_RECORDED, None),
                 ((None, "TOO_BIG"), "TOO_LONG", chat.NOTE_TOO_LONG, None),
                 ((None, "GONE"), "GONE", voice_worker.NOTE_GONE, None)]
        for k, (audio, outcome, reply, seconds) in enumerate(cases):
            stand.audio = audio
            heard_before = len(stand.heard)
            store.handle_inbound(c, "TELEGRAM", user, note(f"81{k}", seconds=None))
            assert voice_worker.hear_one(c) == outcome, outcome
            last = rows(c, sub)[-1]
            assert (last["status"], last["outcome"], last["seconds"], last["media_enc"]) == ("DONE", outcome, seconds, None)
            assert stand.sent[-1]["chat_id"] == user and stand.sent[-1]["text"] == reply["text"]
            assert len(stand.heard) == heard_before + (1 if outcome == "NO_PLACE" else 0)
        assert len(stand.sent) == len(cases)

        stand.audio, stand.words = (ogg(4), None), ([" ", ""], None)                         # the service heard no words
        store.handle_inbound(c, "TELEGRAM", user, note("819"))
        assert voice_worker.hear_one(c) == "NO_WORDS" and stand.sent[-1]["text"] == voice_worker.NOTE_NO_WORDS["text"]
    finally:
        forget(c, [user], [])


def test_a_service_or_a_fetch_that_fails_is_tried_three_times_then_the_person_is_told(db, switch, stand):
    c = db
    from app import voice_worker
    from app.channels import chat, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    try:
        sub = onboard(c, user, pts[0], pts[-1])

        stand.words = (None, "the service is down")
        store.handle_inbound(c, "TELEGRAM", user, note("820"))
        nid = rows(c, sub)[-1]["note_id"]
        for tries in (1, 2):
            assert voice_worker.tick(c) == 1                                                  # one try a pass: the next comes a tick later
            r = one(c, nid)
            assert (r["status"], r["attempts"], r["outcome"]) == ("QUEUED", tries, None) and r["media_enc"] is not None and stand.sent == []
        assert voice_worker.hear_one(c) == "SERVICE_DOWN"
        r = one(c, nid)
        assert (r["status"], r["attempts"], r["outcome"], r["media_enc"]) == ("DONE", 3, "SERVICE_DOWN", None)
        assert len(stand.heard) == 3 and [p["text"] for p in stand.sent] == [chat.NOTE_CANNOT_LISTEN["text"]]

        for k, failure in enumerate(((None, "ReadTimeout"), RuntimeError("a fault inside the loop"))):     # a slow provider; a bug
            stand.audio, stand.sent[:], stand.heard[:] = failure, [], []
            store.handle_inbound(c, "TELEGRAM", user, note(f"83{k}"))
            nid = rows(c, sub)[-1]["note_id"]
            assert [voice_worker.hear_one(c) for _ in range(3)] == ["RETRY", "RETRY", "SERVICE_DOWN"]
            assert one(c, nid)["attempts"] == 3 and stand.heard == [] and len(stand.sent) == 1
            assert voice_worker.hear_one(c) is None                                           # the queue is not blocked by it
    finally:
        forget(c, [user], [])


def test_a_note_left_too_long_and_the_eleventh_of_the_day_are_refused_before_anything_is_fetched(db, switch, stand):
    c = db
    from app import voice_worker
    from app.channels import store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    try:
        sub = onboard(c, user, pts[0], pts[-1])

        store.handle_inbound(c, "TELEGRAM", user, note("840"))
        nid = rows(c, sub)[-1]["note_id"]
        c.execute("UPDATE client.voice_note SET created_at = now() - make_interval(secs => %s) WHERE note_id = %s", (voice_worker.EXPIRE_AFTER_S + 5, nid))
        c.commit()
        assert voice_worker.hear_one(c) == "EXPIRED"
        assert one(c, nid)["media_enc"] is None and stand.sent[-1]["text"] == voice_worker.NOTE_LATE["text"] and stand.fetched == []

        for _ in range(voice_worker.NOTES_PER_DAY - 1):
            put(c, sub)
        put(c, sub, outcome="OVER_LIMIT")                                                     # a refused note does not use up the day
        put(c, sub, made_s_ago=21 * 3600, done_s_ago=21 * 3600)                              # nor does yesterday's
        store.handle_inbound(c, "TELEGRAM", user, note("841"))
        assert voice_worker.hear_one(c) == "NO_PLACE"                                         # the tenth is heard
        store.handle_inbound(c, "TELEGRAM", user, note("842"))
        assert voice_worker.hear_one(c) == "OVER_LIMIT"                                       # the eleventh
        assert stand.sent[-1]["text"] == voice_worker.NOTE_LIMIT["text"] and len(stand.fetched) == 1
        assert rows(c, sub)[-1]["media_enc"] is None
    finally:
        forget(c, [user], [])


def test_two_loops_never_take_the_same_note(db, switch):
    c = db
    import app.db as d
    from app import voice_worker
    from app.channels import store
    from app.config import PII_KEY

    waiting = c.execute("SELECT count(*) AS n FROM client.voice_note WHERE status = 'QUEUED'").fetchone()["n"]
    c.rollback()
    if waiting:
        pytest.skip("other voice notes are waiting in this database")
    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        store.handle_inbound(c, "TELEGRAM", user, note("850"))
        store.handle_inbound(c, "TELEGRAM", user, note("851", media=MEDIA + "-2"))
        first, second = (r["note_id"] for r in rows(c, sub))
        c.commit()
        with d.pool.connection() as c2, d.pool.connection() as c3:
            a = c.execute(voice_worker._TAKE, {"key": PII_KEY}).fetchone()                    # the first loop holds its note, not yet finished
            b = c2.execute(voice_worker._TAKE, {"key": PII_KEY}).fetchone()
            nothing = c3.execute(voice_worker._TAKE, {"key": PII_KEY}).fetchone()
            assert (a["note_id"], a["media"], a["chan_id"]) == (first, MEDIA, user)
            assert (b["note_id"], b["media"]) == (second, MEDIA + "-2") and nothing is None
            c.rollback()                                                                      # the first loop dies mid-note: its note waits again
            assert c3.execute(voice_worker._TAKE, {"key": PII_KEY}).fetchone()["note_id"] == first
            c2.rollback()
            c3.rollback()
    finally:
        forget(c, [user], [])


def test_a_note_nobody_took_makes_the_next_one_be_told_and_hearing_it_opens_the_door_again(db, switch, stand, monkeypatch):
    c = db
    from app import voice_worker
    from app.channels import chat, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        assert store.handle_inbound(c, "TELEGRAM", user, note("860")) == [chat.NOTE_TAKEN]
        monkeypatch.setattr(store, "NOTE_WAIT_S", 0)                                          # as if that note had waited its minute: nobody is listening
        assert store.handle_inbound(c, "TELEGRAM", user, note("861")) == [chat.NOTE_CANNOT_LISTEN]
        assert len(rows(c, sub)) == 1
        assert voice_worker.hear_one(c) == "NO_PLACE"                                         # the loop is back and takes the waiting note
        assert store.handle_inbound(c, "TELEGRAM", user, note("862")) == [chat.NOTE_TAKEN]
        assert len(rows(c, sub)) == 2
    finally:
        forget(c, [user], [])


def test_rows_of_finished_notes_are_removed_after_thirty_days_and_waiting_ones_are_not(db, switch):
    c = db
    from app import voice_worker

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    day = 86400
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        old = put(c, sub, made_s_ago=31 * day, done_s_ago=31 * day)
        recent = put(c, sub, made_s_ago=29 * day, done_s_ago=29 * day)
        waiting = put(c, sub, status="QUEUED", outcome=None, made_s_ago=40 * day, done_s_ago=None)
        assert voice_worker.purge(c) >= 1
        assert [r["note_id"] for r in rows(c, sub)] == [recent, waiting] and old < recent
    finally:
        forget(c, [user], [])


# ---------------------------------------------------------------- what a note says, against the real place index

@pytest.fixture
def sheet(db):
    """sheet() reads every sentence of tests/data/voice_notes.csv, as written, with the chat's own function and this
    database's place index. Reads only."""
    c = db
    c.rollback()
    here = c.execute("SELECT EXISTS (SELECT 1 FROM geo.gazetteer WHERE lower(canonical) = 'ameerpet' AND geom && ST_Expand(ST_SetSRID(ST_MakePoint(78.4483, 17.4375), 4326), 0.05)) AS yes").fetchone()["yes"]
    c.rollback()
    if not here:
        pytest.skip("the voice note sheet is for Hyderabad and this place index is another city's, or is empty")
    from app import gazetteer

    def read(heard_by_note: dict | None = None) -> list[dict]:
        notes = vs.load()
        results = vs.understood(notes, heard_by_note or {n.id: [[n.say]] for n in notes}, lambda t: gazetteer.suggest(c, t))
        c.rollback()
        return results

    return read


def test_voice_notes_are_read_at_least_as_well_as_when_the_floor_was_recorded(db, sheet):
    floors = json.loads(vs.BASELINE.read_text(encoding="utf-8"))["floors"]
    assert vs.AS_WRITTEN in floors
    heard = json.loads(vs.TRANSCRIPTS.read_text(encoding="utf-8")) if vs.TRANSCRIPTS.exists() else {}
    for name, floor in floors.items():
        by_note: dict[str, list[list[str]]] | None = None
        if name != vs.AS_WRITTEN:
            assert name in heard, f"a floor is recorded for {name} and what it heard is not in {vs.TRANSCRIPTS.name}"
            by_note = {}
            for e in heard[name].values():
                by_note.setdefault(e["note"], []).append(e["texts"])
        now = vs.read_tally(sheet(by_note))
        assert vs.below(now, floor) == [], f"{name}: voice notes are read worse than the recorded floor: {now['all']} against {floor['all']}"


def test_the_floor_notices_a_report_word_or_a_joining_word_that_is_removed(db, sheet, monkeypatch):
    from app.channels import voice_note as vn
    floor = json.loads(vs.BASELINE.read_text(encoding="utf-8"))["floors"][vs.AS_WRITTEN]
    monkeypatch.setitem(vn.WORDS, "WATER", [w for w in vn.WORDS["WATER"] if w != "water"])
    worse = vs.below(vs.read_tally(sheet()), floor)
    assert any(line.startswith("en: kind was 15") for line in worse), worse
    monkeypatch.undo()
    monkeypatch.setattr(vn, "AFTER", [w for w in vn.AFTER if w != "దగ్గర"])
    worse = vs.below(vs.read_tally(sheet()), floor)
    assert any(line.startswith("te: offered was") for line in worse), worse


def test_named_places_lie_within_the_snap_distance_as_often_as_when_it_was_chosen(db, sheet):
    from app.channels import voice_note as vn
    base = json.loads(vs.BASELINE.read_text(encoding="utf-8"))
    assert vn.NAMED_SNAP_M == base["named_snap_m"]                  # the constant and the table it was chosen from move together
    then = [p for p in base["road_m"] if p["road_m"] is not None and p["road_m"] <= vn.NAMED_SNAP_M]
    assert len(then) == 10 and len(base["road_m"]) == 12            # a park and a lake have their point far from any road: they get "send a pin"
    c = db
    now = vs.road_distances(c, sheet())
    c.rollback()
    assert sum(1 for p in now if p["road_m"] is not None and p["road_m"] <= vn.NAMED_SNAP_M) >= len(then)


# ---------------------------------------------------------------- from a heard note to a report: ask, then the person's Yes
# The sentences are what a speech service would hand over; the place index, the road network and the report are real.

@pytest.fixture
def city(db):
    """These tests name places in Hyderabad."""
    c = db
    c.rollback()
    here = c.execute("SELECT EXISTS (SELECT 1 FROM geo.gazetteer WHERE canonical = 'Tolichowki Flyover') AND "
                     "EXISTS (SELECT 1 FROM geo.gazetteer WHERE canonical = 'Outer Ring Road' AND feature_class = 'ROAD') AS yes").fetchone()["yes"]
    c.rollback()
    if not here:
        pytest.skip("this place index is not Hyderabad's, or is empty")


def say(c, stand, user: str, sentence: str, msg_id: str) -> tuple[str | None, list[dict]]:
    """The person sends a voice note and the loop hears it as `sentence`. -> (how the note ended, what the loop sent)."""
    from app import voice_worker
    from app.channels import store
    stand.words = ([sentence], None)
    store.handle_inbound(c, "TELEGRAM", user, note(msg_id, media=MEDIA + msg_id))
    before = len(stand.sent)
    return voice_worker.hear_one(c), stand.sent[before:]


def tap(c, user: str, sent: dict, title: str) -> list[dict]:
    """Press the button with this title under a message the loop sent."""
    from app.channels import store
    (data,) = [b[0]["callback_data"] for b in sent["reply_markup"]["inline_keyboard"] if b[0]["text"] == title]
    return store.handle_inbound(c, "TELEGRAM", user, {"kind": "button", "id": data})


def talk(c, user: str) -> dict:
    from app.channels import store
    r = c.execute("SELECT step, data, data::text AS raw FROM client.chat_state WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s", (store.ident("TELEGRAM", user),)).fetchone()
    c.commit()
    return r


def made(c, sub: int) -> list[dict]:
    """The reports this person made, each with how far it lies from the nearest road."""
    r = c.execute(
        """
        SELECT r.kind, r.via, r.zone_id, ST_Y(r.geom) AS lat, ST_X(r.geom) AS lng,
               (SELECT min(ST_Distance(e.geom::geography, r.geom::geography)) FROM net.edge e WHERE e.geom && ST_Expand(r.geom, 0.001)) AS road_m
        FROM client.report r WHERE r.sub_id = %s ORDER BY r.report_id
        """, (sub,)).fetchall()
    c.commit()
    return r


def away(c, sub: int) -> list[int]:
    c.rollback()
    return [r["zone_id"] for r in c.execute("SELECT DISTINCT zone_id FROM client.report WHERE sub_id = %s AND zone_id IS NOT NULL", (sub,)).fetchall()]


def metres(c, a: tuple[float, float], b: tuple[float, float]) -> float:
    m = c.execute("SELECT ST_Distance(ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) AS m",
                  (a[1], a[0], b[1], b[0])).fetchone()["m"]
    c.commit()
    return float(m)


def test_yes_to_the_question_makes_one_report_at_the_named_place_and_what_was_understood_is_gone(db, switch, stand, city):
    c = db
    from app.channels import chat, store, voice_note

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        outcome, sent = say(c, stand, user, "water at Tolichowki flyover", "900")
        assert outcome == "PLACE" and [m["text"] for m in sent] == ["Water on the road at Tolichowki Flyover. Report it?"]
        assert [b[0]["text"] for b in sent[0]["reply_markup"]["inline_keyboard"]] == ["Yes, report it", "No"]
        asked = talk(c, user)
        assert asked["step"] == "NOTE_CONFIRM" and made(c, sub) == []                         # asked, and nothing reported yet
        place = asked["data"]["note"]["places"][0]
        assert place["name"] == "Tolichowki Flyover" and "water at" not in asked["raw"]      # the index's name and point are held, not what was said

        replies = tap(c, user, sent[0], "Yes, report it")
        assert len(replies) == 1 and ("Noted on " in replies[0]["text"] or "matches a report already on " in replies[0]["text"])
        (report,) = made(c, sub)
        assert (report["kind"], report["via"]) == ("WATER", "NOTE") and report["zone_id"] is not None
        assert report["road_m"] < 1.0                                                         # on a road,
        assert metres(c, (report["lat"], report["lng"]), (place["lat"], place["lng"])) <= voice_note.NAMED_SNAP_M      # the one nearest the place
        after = talk(c, user)
        assert after["step"] == "DONE" and "note" not in after["data"] and "Tolichowki" not in after["raw"]

        assert tap(c, user, sent[0], "Yes, report it") == [chat.NOTE_CLOSED]                  # the same button again
        assert store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "yes"})[0]["text"].startswith("You are set")
        assert len(made(c, sub)) == 1
    finally:
        forget(c, [user], away(c, sub) if sub else [])


def test_no_cancel_a_late_yes_and_delete_make_no_report(db, switch, stand, city):
    c = db
    from app.channels import chat, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        idh = store.ident("TELEGRAM", user)
        last = c.execute("SELECT COALESCE(max(report_id), 0) AS n FROM client.report").fetchone()["n"]

        _, sent = say(c, stand, user, "water at Tolichowki flyover", "910")
        assert tap(c, user, sent[0], "No") == [chat.NOTE_NOTHING] and talk(c, user)["step"] == "DONE"

        _, sent = say(c, stand, user, "water at Tolichowki flyover", "911")
        assert store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "CANCEL"}) == [chat.NOTE_NOTHING]
        assert c.execute("SELECT stopped_at FROM client.subscriber WHERE sub_id = %s", (sub,)).fetchone()["stopped_at"] is None      # CANCEL ended the question, not the alerts
        assert tap(c, user, sent[0], "Yes, report it") == [chat.NOTE_CLOSED]                  # Yes after CANCEL

        _, sent = say(c, stand, user, "water at Tolichowki flyover", "912")
        c.execute("UPDATE client.chat_state SET data = jsonb_set(data, '{note,at}', to_jsonb(extract(epoch FROM now()) - %s)) WHERE channel = 'TELEGRAM' AND channel_id_hmac = %s",
                  (chat.NOTE_ANSWER_S + 1, idh))
        c.commit()
        assert tap(c, user, sent[0], "Yes, report it") == [chat.NOTE_CLOSED]                  # the question was left unanswered too long
        after = talk(c, user)
        assert after["step"] == "DONE" and "Tolichowki" not in after["raw"]
        assert made(c, sub) == []

        _, sent = say(c, stand, user, "water at Tolichowki flyover", "913")
        assert "Erased" in store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "DELETE"})[0]["text"]
        assert tap(c, user, sent[0], "Yes, report it") == [chat.NOTE_CLOSED]                  # nothing is left to report from
        assert c.execute("SELECT count(*) AS n FROM client.report WHERE report_id > %s", (last,)).fetchone()["n"] == 0      # a report outlives DELETE, so none was made at all
        assert talk(c, user)["step"] == "NEW"
    finally:
        forget(c, [user], away(c, sub) if sub else [])


def test_a_second_note_replaces_the_question_and_only_its_own_yes_reports(db, switch, stand, city):
    c = db
    from app.channels import chat

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        _, first = say(c, stand, user, "water at Tolichowki flyover", "920")
        outcome, second = say(c, stand, user, "accident at Paradise signal", "921")
        assert outcome == "PLACE" and second[0]["text"] == "Accident at Paradise. Report it?"
        replies = tap(c, user, first[0], "Yes, report it")                                    # Yes under the first question
        assert replies[0] == chat.NOTE_CLOSED and replies[1]["text"] == "Accident at Paradise. Report it?" and made(c, sub) == []
        tap(c, user, second[0], "Yes, report it")
        (report,) = made(c, sub)
        assert (report["kind"], report["via"]) == ("ACCIDENT", "NOTE")
        assert all(r["outcome"] == "PLACE" and r["media_enc"] is None for r in rows(c, sub))
    finally:
        forget(c, [user], away(c, sub) if sub else [])


@pytest.mark.parametrize("words, count, pick", [
    ("accident near secundrabad station", 2, 2),                # two places the index holds for the station
    ("accident near hitec city metro", 3, 3)])                  # three: two places called HITEC City, told apart by road, and the flyover
def test_one_of_the_places_offered_is_picked_and_is_still_confirmed(db, switch, stand, city, words, count, pick):
    c = db
    from app.channels import store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        outcome, sent = say(c, stand, user, words, "930")
        offered = (talk(c, user)["data"].get("note") or {}).get("places") or []
        if outcome != "PICK" or len(offered) != count:
            pytest.skip(f"this place index no longer offers {count} places for {words!r} (it came to {outcome}, {len(offered)})")
        lines = sent[0]["text"].split("\n")
        assert lines[0] == "Accident. Which place do you mean?" and lines[-1] == "Send CANCEL if it is none of these."
        assert [b[0]["text"] for b in sent[0]["reply_markup"]["inline_keyboard"]] == [str(i) for i in range(1, count + 1)]
        assert all(line.startswith(f"{i}. {p['name']}") for i, (line, p) in enumerate(zip(lines[1:-1], offered), 1))
        assert len({line.split(". ", 1)[1].lower() for line in lines[1:-1]}) == count          # no two lines read the same

        chosen = offered[pick - 1]
        question = tap(c, user, sent[0], str(pick))
        assert question[0]["text"] == f"Accident at {chosen['name']}. Report it?" and made(c, sub) == []            # picked, and still asked
        assert talk(c, user)["step"] == "NOTE_CONFIRM"
        store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "yes"})
        (report,) = made(c, sub)
        assert (report["kind"], report["via"]) == ("ACCIDENT", "NOTE")
        assert metres(c, (report["lat"], report["lng"]), (chosen["lat"], chosen["lng"])) <= 150.0
    finally:
        forget(c, [user], away(c, sub) if sub else [])


def test_no_place_an_area_and_a_road_ask_for_the_pin_and_the_pin_makes_the_report(db, switch, stand, city):
    """A road is named and never placed by its name: "ORR" and "Tank Bund" get the pin question, and the report is put
    where the person's pin is."""
    c = db
    from app.channels import reports, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        _, spot = ridden_stretch(pts[0], pts[-1])
        cases = [("Water on the road here.", "NO_PLACE", "Water on the road, but I did not catch where. Share the exact spot as a location pin"),
                 ("accident kukatpally lo", "AREA", "Accident in Kukatpally. That is a whole area. Share the exact spot as a location pin"),
                 ("There is a barricade on Tank Bund.", "ROAD", "Road closed on Tank Bund Road. A road is too long to mark from its name. Share the exact spot"),
                 ("accident on ORR", "ROAD", "Accident on Outer Ring Road. A road is too long to mark from its name. Share the exact spot")]
        for k, (sentence, why, starts) in enumerate(cases):
            outcome, sent = say(c, stand, user, sentence, f"94{k}")
            assert outcome == why and sent[0]["text"].startswith(starts), sentence
            assert sent[0]["reply_markup"]["keyboard"][0][0]["request_location"] is True and "inline_keyboard" not in sent[0]["reply_markup"]
            asked = talk(c, user)
            assert asked["step"] == "NOTE_PIN" and '"lat"' not in asked["raw"]               # no point is held for an area or a road
            assert store.handle_inbound(c, "TELEGRAM", user, {"kind": "text", "text": "yes"})[0]["text"].startswith(starts)     # Yes is not a pin
            assert made(c, sub) == []

        replies = store.handle_inbound(c, "TELEGRAM", user, {"kind": "location", "lat": spot["lat"], "lng": spot["lng"]})      # the pin for the last question
        assert "Noted on " in replies[0]["text"] or "matches a report already on " in replies[0]["text"]
        (report,) = made(c, sub)
        assert (report["kind"], report["via"]) == ("ACCIDENT", "CHAT")                        # a pinned report like any other
        assert metres(c, (report["lat"], report["lng"]), (spot["lat"], spot["lng"])) <= reports.SNAP_M      # where the person is: the road's own point was never held
        assert talk(c, user)["step"] == "DONE"
    finally:
        forget(c, [user], away(c, sub) if sub else [])


def test_a_named_place_with_no_road_close_enough_asks_for_the_pin(db, switch, stand, city):
    c = db
    from app.channels import reports, voice_note

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        lake = c.execute("SELECT ST_Y(ST_Centroid(geom)) AS lat, ST_X(ST_Centroid(geom)) AS lng FROM geo.gazetteer WHERE canonical = 'Hussain Sagar' AND feature_class = 'LANDMARK' LIMIT 1").fetchone()
        c.commit()
        if lake is None or reports.road_near(c, lake["lat"], lake["lng"], voice_note.NAMED_SNAP_M) is not None:
            pytest.skip("Hussain Sagar is not in this index with its point out on the water")
        outcome, sent = say(c, stand, user, "water near Hussain Sagar", "950")
        assert outcome == "NO_ROAD" and sent[0]["text"].startswith("Water on the road at Hussain Sagar, but I cannot place that on a road. Share the exact spot")
        assert talk(c, user)["step"] == "NOTE_PIN" and made(c, sub) == []
        assert reports.create(c, sub, "WATER", lake["lat"], lake["lng"], via="NOTE", snap_m=voice_note.NAMED_SNAP_M) == {"ok": False, "reason": "no_road"}
        c.rollback()
    finally:
        forget(c, [user], away(c, sub) if sub else [])


def test_the_daily_limit_holds_for_a_report_made_from_a_note(db, switch, stand, city):
    c = db
    from app.config import REPORTS_PER_DAY

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        for _ in range(REPORTS_PER_DAY):
            c.execute("INSERT INTO client.report (sub_id, kind, geom) VALUES (%s, 'WATER', ST_SetSRID(ST_MakePoint(%s, %s), 4326))", (sub, pts[0]["lng"], pts[0]["lat"]))
        c.commit()
        _, sent = say(c, stand, user, "water at Tolichowki flyover", "960")
        replies = tap(c, user, sent[0], "Yes, report it")
        assert replies[0]["text"].startswith("You have reached today's limit for reports.")
        assert len(made(c, sub)) == REPORTS_PER_DAY and all(r["via"] is None for r in made(c, sub))
        assert talk(c, user)["step"] == "DONE"
    finally:
        c.rollback()
        c.execute("DELETE FROM client.report WHERE sub_id = %s AND zone_id IS NULL", (sub,))      # the rows this test wrote itself; a report outlives its subscriber
        c.commit()
        forget(c, [user], away(c, sub) if sub else [])


def test_a_note_that_says_it_is_gone_or_names_nothing_to_report_is_answered_and_reports_nothing(db, switch, stand, city):
    c = db
    from app.channels import chat, store

    _, pts = long_road(c)
    user = "pytest-note-" + uuid.uuid4().hex[:8]
    switch(True)
    sub = None
    try:
        sub = onboard(c, user, pts[0], pts[-1])
        for k, (sentence, why, reply) in enumerate([("Tank Bund is not closed now.", "NOT_THERE", chat.NOTE_NOT_THERE), ("చార్మినార్ దగ్గర నీళ్లు లేవు.", "NOT_THERE", chat.NOTE_NOT_THERE),
                                                    ("I am near Charminar.", "UNKNOWN", chat.NOTE_UNKNOWN),
                                                    ("accident and water logging near Charminar", "MANY", chat.NOTE_MANY)]):
            outcome, sent = say(c, stand, user, sentence, f"97{k}")
            assert outcome == why and [m["text"] for m in sent] == [reply["text"]], sentence
            assert talk(c, user)["step"] == "DONE" and rows(c, sub)[-1]["outcome"] == why
        # what the loop tells the conversation can never come from a person: sent in through a channel, it is dropped
        forged = {"kind": "note_read", "note": 1, "why": "PLACE", "note_kind": "WATER", "places": [{"name": "Anywhere", "lat": pts[0]["lat"], "lng": pts[0]["lng"]}]}
        assert store.handle_inbound(c, "TELEGRAM", user, forged) == [] and talk(c, user)["step"] == "DONE"
        assert made(c, sub) == []
    finally:
        forget(c, [user], away(c, sub) if sub else [])
