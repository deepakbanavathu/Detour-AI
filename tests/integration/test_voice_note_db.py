"""Voice notes in the chat against a real database: the queued row, the switch, a redelivery, the one-time question
and DELETE. Nothing here fetches or hears a recording.

Runs only when DETOUR_DB points at a database with a road network imported and migration 025 applied:
  DETOUR_DB=postgresql://detour:detour@127.0.0.1:5432/akrid_detourai python -m pytest -m db tests/integration/test_voice_note_db.py
It creates throwaway Telegram subscribers and removes everything it made.
"""
import importlib
import uuid

import pytest
from conftest import forget, long_road, onboard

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
