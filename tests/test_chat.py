"""The onboarding conversation: every path a person can take through it."""
import pytest

from app.channels import chat


def t(text):
    return {"kind": "text", "text": text}


def b(i):
    return {"kind": "button", "id": i}


def loc(lat, lng):
    return {"kind": "location", "lat": lat, "lng": lng}


def run(msgs, state=None):
    """Feed messages through; return (state, last replies, all effects)."""
    effects, replies = [], []
    for m in msgs:
        state, replies, e = chat.step(state, m)
        effects += e
    return state, replies, effects


HAPPY = [t("hi"), b("consent_yes"), b("veh_2w"), loc(17.4486, 78.3908), loc(17.4126, 78.4480), b("win_both")]


def test_happy_path_ends_subscribed_with_both_windows():
    state, replies, effects = run(HAPPY)
    assert state == {"step": "DONE", "data": {"profile": "2W", "windows": "both", "consent_version": chat.CONSENT_VERSION}}
    assert [e["do"] for e in effects] == ["consent", "hold_home", "hold_work", "subscribe"]
    assert effects[-1] == {"do": "subscribe", "profile": "2W", "windows": [(420, 600), (1020, 1260)]}
    assert "You are set" in replies[0]["text"]


def test_first_message_shows_the_notice_before_anything_is_kept():
    state, replies, effects = chat.step(None, t("hello"))
    assert state["step"] == "CONSENT" and effects == []
    r = replies[0]
    assert r["type"] == "buttons" and [i for i, _ in r["buttons"]] == ["consent_yes", "consent_no"]
    for must in ("start and end pins", "does not track", "REPORT, the pin you share", "STOP", "DELETE", "18 or older", "DetourAI"):
        assert must in r["text"]


def test_declining_consent_keeps_nothing():
    state, replies, effects = run([t("hi"), b("consent_no")])
    assert state == {"step": "NEW", "data": {}} and effects == [] and "Nothing was saved" in replies[0]["text"]


def test_typed_answers_work_as_well_as_buttons():
    state, _, effects = run([t("hi"), t("yes"), t("I ride a scooter"), loc(17.44, 78.39), loc(17.41, 78.44), t("morning")])
    assert state["data"] == {"profile": "2W", "windows": "am", "consent_version": chat.CONSENT_VERSION} and effects[-1]["windows"] == [(420, 600)]
    state, _, _ = run([t("hi"), t("Yes"), t("car")])
    assert state["data"]["profile"] == "4W" and state["step"] == "HOME"


@pytest.mark.parametrize("upto,expect_type", [(2, "buttons"), (3, "ask_location"), (4, "ask_location"), (5, "buttons")])
def test_unexpected_input_re_asks_the_same_question(upto, expect_type):
    state, _, _ = run(HAPPY[:upto])
    before = state["step"]
    state, replies, effects = chat.step(state, t("what?"))
    assert state["step"] == before and effects == [] and replies[0]["type"] == expect_type


def test_text_instead_of_a_pin_explains_what_is_needed():
    state, _, _ = run(HAPPY[:3])
    _, replies, _ = chat.step(state, t("Madhapur"))
    assert "location pin" in replies[0]["text"]


@pytest.mark.parametrize("n", range(1, 7))
def test_stop_works_at_every_step(n):
    state, _, _ = run(HAPPY[:n])
    state, replies, effects = chat.step(state, t("stop"))
    assert state["step"] == "STOPPED" and effects == [{"do": "stop"}] and "Alerts are off" in replies[0]["text"]


@pytest.mark.parametrize("n", range(1, 7))
def test_delete_works_at_every_step_and_resets(n):
    state, _, _ = run(HAPPY[:n])
    state, replies, effects = chat.step(state, t("DELETE"))
    assert state == {"step": "NEW", "data": {}} and effects == [{"do": "delete"}] and "Erased" in replies[0]["text"]


def test_start_after_stop_resumes_a_finished_setup_and_restarts_an_unfinished_one():
    state, _, _ = run(HAPPY + [t("STOP")])
    state, replies, effects = chat.step(state, t("start"))
    assert state["step"] == "DONE" and effects == [{"do": "resume"}]
    state, _, _ = run(HAPPY[:3] + [t("STOP")])
    state, replies, effects = chat.step(state, t("START"))
    assert state["step"] == "CONSENT" and effects == [] and replies[0]["type"] == "buttons"


def test_show_describes_what_is_kept_without_revealing_pins():
    state, _, _ = run(HAPPY)
    _, replies, effects = chat.step(state, t("show"))
    text = replies[0]["text"]
    assert effects == [] and "two-wheeler" in text and "mornings" in text and "encrypted" in text
    assert "17.4" not in text and "78.3" not in text
    _, replies, _ = chat.step(None, t("SHOW"))
    assert replies[0]["text"] == "Nothing is kept for this chat yet."


def test_reset_keeps_consent_and_asks_for_the_route_again():
    state, _, _ = run(HAPPY)
    state, replies, effects = chat.step(state, t("reset"))
    assert state["step"] == "VEHICLE" and effects == [{"do": "clear_corridors"}] and replies[0] is chat.ASK_VEHICLE


def test_done_state_answers_anything_with_short_help():
    state, _, _ = run(HAPPY)
    state2, replies, effects = chat.step(state, t("thanks"))
    assert state2 == state and effects == [] and "STOP" in replies[0]["text"]
    _, replies, _ = chat.step(state, t("help"))
    assert replies[0]["text"] == chat.HELP


def test_buttons_respect_whatsapp_limits():
    for r in (chat.ASK_CONSENT, chat.ASK_VEHICLE, chat.ASK_WINDOWS, chat.ASK_REPORT_KIND, chat.ASK_REPORT_CONSENT):
        assert len(r["buttons"]) <= 3 and all(len(title) <= 20 for _, title in r["buttons"]) and len(r["text"]) <= 1024


def test_distance_helper():
    assert 6000 < chat._dist_m((17.4486, 78.3908), (17.4126, 78.4480)) < 8000
    assert chat._dist_m((17.4486, 78.3908), (17.4487, 78.3909)) < chat.MIN_TRIP_M



def test_what_to_do_next_is_said_by_where_setup_stopped():
    for word, lead in (("REPORT", "Finish setting up your route first, then you can report. "), ("ROUTE", "Your live route page is ready once your route is set up. ")):
        assert chat.step(None, t(word))[1][0]["text"] == lead + "Say hi to begin."
        assert chat.step({"step": "CONSENT", "data": {}}, t(word))[1][0]["text"] == lead + "Say hi to begin."
        assert chat.step({"step": "STOPPED", "data": {}}, t(word))[1][0]["text"] == lead + "Send START to turn alerts back on."
        assert chat.step({"step": "HOME", "data": {"profile": "2W"}}, t(word))[1][0]["text"] == lead + "You are a few answers away."


# ---------------------------------------------------------------- voice notes in the chat (VOICE_NOTES=1)

def v(seconds=6, recorded=True, media="media-1", msg_id="77"):
    return {"kind": "voice", "media": media, "seconds": seconds, "recorded": recorded, "msg_id": msg_id}


@pytest.fixture
def notes_on(monkeypatch):
    """The conversation as it is on a server started with VOICE_NOTES=1: wording and consent version are fixed at start."""
    import importlib

    from app import config
    monkeypatch.setenv("VOICE_NOTES", "1")
    importlib.reload(config)
    importlib.reload(chat)
    yield
    monkeypatch.undo()
    importlib.reload(config)
    importlib.reload(chat)


def test_voice_notes_are_off_unless_the_setting_is_exactly_one(monkeypatch):
    import importlib

    from app import config
    try:
        for value, on in ((None, False), ("", False), ("0", False), ("true", False), ("1", True)):
            if value is None:
                monkeypatch.delenv("VOICE_NOTES", raising=False)
            else:
                monkeypatch.setenv("VOICE_NOTES", value)
            assert importlib.reload(config).VOICE_NOTES is on, value
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_with_voice_notes_off_the_words_and_the_consent_version_are_as_before():
    assert chat.CONSENT_VERSION == "2026-11-v2"
    assert "voice note" not in chat.NOTICE and "voice note" not in chat.ASK_REPORT_CONSENT["text"]
    assert chat.ASK_REPORT_CONSENT["text"].startswith("Reports are new. The pin you share for a report is kept with it")
    # someone who answered the v3 question while notes were on is not asked about reports again once they are off
    s, r, e = chat.step({"step": "DONE", "data": {"profile": "2W", "windows": "both", "consent_version": "2026-12-v3"}}, t("REPORT"))
    assert s["step"] == "REPORT_KIND" and r[0] is chat.ASK_REPORT_KIND and e == []


def test_with_voice_notes_on_the_notice_and_the_question_say_what_happens_to_a_note(notes_on):
    assert chat.CONSENT_VERSION == "2026-12-v3"
    for said in (chat.NOTICE, chat.ASK_REPORT_CONSENT["text"]):
        assert "voice note" in said and "speech service" in said and "recording is not kept" in said and "pin you share" in said
    for r in (chat.ASK_CONSENT, chat.ASK_REPORT_CONSENT):
        assert len(r["buttons"]) <= 3 and all(len(title) <= 20 for _, title in r["buttons"]) and len(r["text"]) <= 1024
    state, _, effects = run(HAPPY)
    assert state["data"]["consent_version"] == "2026-12-v3" and effects[0] == {"do": "consent", "version": "2026-12-v3"}


def test_a_voice_note_from_a_person_who_is_set_up_is_queued(notes_on):
    done, _, _ = run(HAPPY)
    state, replies, effects = chat.step(done, v())
    assert state == done and replies == [chat.NOTE_TAKEN]
    assert effects == [{"do": "voice_note", "media": "media-1", "seconds": 6, "msg_id": "77"}]
    _, replies, effects = chat.step(done, v(seconds=None))             # WhatsApp does not say how long a note is
    assert replies == [chat.NOTE_TAKEN] and effects[0]["seconds"] is None
    _, replies, effects = chat.step(done, v(seconds=chat.MAX_NOTE_S))
    assert replies == [chat.NOTE_TAKEN] and len(effects) == 1


def test_a_forwarded_note_a_sound_file_and_a_long_note_are_refused_in_words(notes_on):
    done, _, _ = run(HAPPY)
    state, replies, effects = chat.step(done, v(recorded=False))
    assert state == done and effects == [] and replies == [chat.NOTE_NOT_RECORDED] and "forwarded" in replies[0]["text"]
    state, replies, effects = chat.step(done, v(seconds=chat.MAX_NOTE_S + 1))
    assert state == done and effects == [] and replies == [chat.NOTE_TOO_LONG] and "30 seconds" in replies[0]["text"]
    # neither is worth the one-time question: a person who has not answered it yet gets the same refusal
    old = {"step": "DONE", "data": {**done["data"], "consent_version": "2026-11-v2"}}
    assert chat.step(old, v(recorded=False))[0]["step"] == "DONE" and chat.step(old, v(seconds=200))[0]["step"] == "DONE"


@pytest.mark.parametrize("n", range(0, 6))
def test_a_voice_note_before_setup_is_finished_changes_nothing(notes_on, n):
    before, _, _ = run(HAPPY[:n]) if n else ({"step": "NEW", "data": {}}, [], [])
    state, replies, effects = chat.step(before, v())
    assert state == before and effects == [] and len(replies) == 1
    assert replies[0]["text"].startswith("Finish setting up your route first, then you can send a voice note. ")
    assert replies[0]["text"].endswith("Say hi to begin." if n < 2 else "You are a few answers away.")


def test_a_voice_note_while_alerts_are_stopped_says_how_to_start_again(notes_on):
    stopped, _, _ = run(HAPPY + [t("STOP")])
    state, replies, effects = chat.step(stopped, v())
    assert state == stopped and effects == [] and replies[0]["text"].endswith("Send START to turn alerts back on.")


def test_a_person_who_agreed_before_voice_notes_is_asked_once_and_sends_the_note_again(notes_on):
    old = {"step": "DONE", "data": {"profile": "2W", "windows": "both", "consent_version": "2026-11-v2"}}
    asked, replies, effects = chat.step(old, v())
    assert asked["step"] == "NOTE_CONSENT" and replies == [chat.ASK_REPORT_CONSENT] and effects == []
    assert "media-1" not in str(asked)                                  # nothing of the note is kept before the answer
    again, replies, effects = chat.step(asked, v(media="media-2"))     # a second note is not an answer
    assert again == asked and replies == [chat.ASK_REPORT_CONSENT] and effects == []
    again, replies, effects = chat.step(asked, t("what?"))
    assert again == asked and replies == [chat.ASK_REPORT_CONSENT] and effects == []

    yes, replies, effects = chat.step(asked, b("rep_ok"))
    assert yes["step"] == "DONE" and yes["data"]["consent_version"] == "2026-12-v3"
    assert replies == [chat.NOTE_SEND_AGAIN] and effects == [{"do": "consent", "version": "2026-12-v3"}]
    _, replies, effects = chat.step(yes, v(media="media-3"))
    assert replies == [chat.NOTE_TAKEN] and effects[0]["media"] == "media-3"

    no, replies, effects = chat.step(asked, b("rep_no"))
    assert no["step"] == "DONE" and no["data"]["consent_version"] == "2026-11-v2" and effects == []
    assert replies[0]["text"] == "No voice note was used. Your alerts carry on as before."
    assert chat.step(no, v())[0]["step"] == "NOTE_CONSENT"              # still not agreed: the next note asks again

    stop, _, effects = chat.step(asked, t("STOP"))
    assert stop["step"] == "STOPPED" and effects == [{"do": "stop"}]
    gone, _, effects = chat.step(asked, t("DELETE"))
    assert gone == {"step": "NEW", "data": {}} and effects == [{"do": "delete"}]


def test_a_voice_note_in_the_middle_of_a_report_is_not_used_and_the_report_carries_on(notes_on):
    done, _, _ = run(HAPPY)
    kind, _, _ = chat.step(done, t("REPORT"))
    state, replies, effects = chat.step(kind, v())
    assert state == kind and effects == [] and replies == [chat.NOTE_MID_REPORT, chat.ASK_REPORT_KIND]
    pin, _, _ = chat.step(kind, b("rep_water"))
    state, replies, effects = chat.step(pin, v())
    assert state == pin and state["data"]["report"]["kind"] == "WATER" and effects == [] and replies == [chat.NOTE_MID_REPORT, chat.ASK_REPORT_PIN]
    _, _, effects = chat.step(state, loc(17.44, 78.39))               # the report is still made from the pin
    assert effects == [{"do": "report", "kind": "WATER", "lat": 17.44, "lng": 78.39}]


def test_with_voice_notes_on_a_report_asks_the_new_question_once_too(notes_on):
    old = {"step": "DONE", "data": {"profile": "2W", "windows": "both", "consent_version": "2026-11-v2"}}
    asked, replies, effects = chat.step(old, t("REPORT"))
    assert asked["step"] == "REPORT_CONSENT" and replies == [chat.ASK_REPORT_CONSENT] and effects == []
    assert chat.step(asked, v())[:2] == (asked, [chat.ASK_REPORT_CONSENT])
    yes, replies, effects = chat.step(asked, b("rep_ok"))
    assert yes["step"] == "REPORT_KIND" and replies == [chat.ASK_REPORT_KIND] and effects == [{"do": "consent", "version": "2026-12-v3"}]


def test_an_answer_to_still_blocked_is_not_disturbed_by_the_voice_note_steps(notes_on):
    asked = {"step": "NOTE_CONSENT", "data": {"profile": "2W", "windows": "both", "consent_version": "2026-11-v2"}}
    state, replies, effects = chat.step(asked, b("zc_y_12"))
    assert state == asked and effects == [{"do": "confirm", "zone": 12, "yes": True}]
