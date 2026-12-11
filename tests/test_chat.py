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


# ---------------------------------------------------------------- a voice note that was heard: ask, then report

FLYOVER = {"name": "Tolichowki Flyover", "lat": 17.3986, "lng": 78.4165, "road": "Tolichowki Road"}
THREE = [{"name": "Bawarchi", "lat": 17.30, "lng": 78.40, "road": "RTC X Road"}, {"name": "Paradise", "lat": 17.44, "lng": 78.49, "road": "MG Road"},
         {"name": "Shah Ghouse", "lat": 17.40, "lng": 78.42, "road": None}]


def understood(why, kind="WATER", places=(), note=41):
    """What the loop that hears notes tells the conversation: never the words, only what they came to."""
    return {"kind": "note_read", "note": note, "why": why, "note_kind": kind, "places": list(places)}


def asked(why="PLACE", places=(FLYOVER,), kind="WATER", note=41, now=1000.0):
    done, _, _ = run(HAPPY)
    return chat.step(done, understood(why, kind, places, note), now=now)


def test_a_note_that_names_a_place_asks_and_reports_nothing_yet(notes_on):
    state, replies, effects = asked()
    assert state["step"] == "NOTE_CONFIRM" and effects == []
    assert replies == [{"type": "buttons", "text": "Water on the road at Tolichowki Flyover. Report it?",
                        "buttons": [("note_yes_41", "Yes, report it"), ("note_no_41", "No")]}]
    assert state["data"]["note"] == {"id": 41, "kind": "WATER", "why": "PLACE", "places": [FLYOVER], "at": 1000.0}
    assert asked(kind="CLOSED")[1][0]["text"].startswith("Road closed at ") and asked(kind="ACCIDENT")[1][0]["text"].startswith("Accident at ")


@pytest.mark.parametrize("answer", [b("note_yes_41"), t("yes"), t("Yes"), t("ok")])
def test_yes_makes_one_report_at_that_place_recorded_as_made_from_a_note(notes_on, answer):
    state, _, _ = asked()
    state, replies, effects = chat.step(state, answer, now=1000.0 + chat.NOTE_ANSWER_S)         # the last moment the question is open
    assert effects == [{"do": "report", "kind": "WATER", "lat": 17.3986, "lng": 78.4165, "via": "NOTE"}] and replies == []
    assert state["step"] == "DONE" and "note" not in state["data"]                               # what was understood is gone with the answer
    assert chat.step(state, b("note_yes_41"), now=1001.0)[1:] == ([chat.NOTE_CLOSED], [])        # a second tap on Yes makes no second report


@pytest.mark.parametrize("answer", [b("note_no_41"), t("no"), t("CANCEL"), t("back")])
def test_no_or_cancel_makes_no_report_and_alerts_stay_on(notes_on, answer):
    state, _, _ = asked()
    state, replies, effects = chat.step(state, answer, now=1010.0)
    assert (state["step"], replies, effects) == ("DONE", [chat.NOTE_NOTHING], []) and "note" not in state["data"]


def test_an_answer_after_the_question_has_closed_reports_nothing(notes_on):
    late = 1000.0 + chat.NOTE_ANSWER_S + 1
    for answer in (b("note_yes_41"), t("yes"), t("CANCEL"), t("1")):
        state, replies, effects = chat.step(asked()[0], answer, now=late)
        assert (state["step"], replies, effects) == ("DONE", [chat.NOTE_CLOSED], []) and "note" not in state["data"], answer
    state, replies, effects = chat.step(asked("NO_PLACE", ())[0], loc(17.44, 78.39), now=late)   # a pin sent for a question that has closed
    assert (state["step"], replies, effects) == ("DONE", [chat.NOTE_CLOSED], [])
    state, replies, effects = chat.step(asked()[0], t("ROUTE"), now=late)                        # anything else is read as on any other day
    assert state["step"] == "DONE" and "note" not in state["data"] and effects == [{"do": "links"}]
    state, replies, effects = chat.step(asked()[0], t("yes"))                                    # no clock given (a unit test): the question stays open
    assert effects and effects[0]["do"] == "report"


def test_anything_that_is_not_an_answer_asks_the_same_question_again(notes_on):
    state, question, _ = asked()
    for m in (t("what?"), t("SHOW"), loc(17.44, 78.39), b("note_1_41")):
        again, replies, effects = chat.step(state, m, now=1010.0)
        assert again == state and replies == question and effects == [], m
    state, replies, effects = chat.step(state, b("zc_y_12"), now=1010.0)                         # an answer to "still blocked?" is its own thing
    assert state["step"] == "NOTE_CONFIRM" and effects == [{"do": "confirm", "zone": 12, "yes": True}]


def test_two_or_three_places_are_listed_and_the_one_picked_is_still_confirmed(notes_on):
    state, replies, effects = asked("PICK", THREE, "ACCIDENT")
    assert state["step"] == "NOTE_PICK" and effects == []
    assert replies == [{"type": "buttons", "text": "Accident. Which place do you mean?\n1. Bawarchi\n2. Paradise\n3. Shah Ghouse\nSend CANCEL if it is none of these.",
                        "buttons": [("note_1_41", "1"), ("note_2_41", "2"), ("note_3_41", "3")]}]
    for m in (t("4"), b("note_yes_41"), t("the second one")):                                    # not a choice: the list again, nothing reported
        assert chat.step(state, m, now=1010.0) == (state, replies, [])
    picked, question, effects = chat.step(state, b("note_2_41"), now=1010.0)
    assert picked["step"] == "NOTE_CONFIRM" and effects == [] and picked["data"]["note"]["places"] == [THREE[1]]
    assert question[0]["text"] == "Accident at Paradise. Report it?" and question[0]["buttons"][0][0] == "note_yes_41"
    _, _, effects = chat.step(picked, b("note_yes_41"), now=1020.0)
    assert effects == [{"do": "report", "kind": "ACCIDENT", "lat": 17.44, "lng": 78.49, "via": "NOTE"}]
    typed, question, _ = chat.step(state, t("3"), now=1010.0)
    assert question[0]["text"] == "Accident at Shah Ghouse. Report it?"
    two, replies, _ = asked("PICK", THREE[:2])
    assert [i for i, _ in replies[0]["buttons"]] == ["note_1_41", "note_2_41"] and chat.step(two, t("3"), now=1010.0)[0]["step"] == "NOTE_PICK"
    assert chat.step(state, t("CANCEL"), now=1010.0)[1:] == ([chat.NOTE_NOTHING], [])


def test_places_of_one_name_are_told_apart_by_their_road_or_the_pin_is_asked_for(notes_on):
    a, b_ = {"name": "HITEC City", "lat": 17.447, "lng": 78.376, "road": "Hitech City Road"}, {"name": "HITEC City", "lat": 17.470, "lng": 78.360, "road": "Kondapur Road"}
    state, replies, _ = asked("PICK", [a, b_, THREE[0]])
    assert "1. HITEC City (on Hitech City Road)\n2. HITEC City (on Kondapur Road)\n3. Bawarchi\n" in replies[0]["text"]
    for same in ([a, {**b_, "road": "Hitech City Road"}], [{**a, "road": None}, {**b_, "road": None}]):
        state, replies, effects = asked("PICK", same)
        assert state["step"] == "NOTE_PIN" and replies[0]["type"] == "ask_location" and effects == []
        assert replies[0]["text"].startswith("Water on the road. More than one place is called HITEC City, and I cannot tell which you mean. Share the exact spot")
    # the index holds one name in more than one case ("NARAYANA", "narayana"): capitals do not tell two places apart
    state, replies, effects = asked("PICK", [{**a, "name": "NARAYANA", "road": None}, {**b_, "name": "narayana", "road": "Temple Road"}, {**b_, "name": "narayana", "road": None}])
    assert state["step"] == "NOTE_PIN" and replies[0]["type"] == "ask_location" and effects == []
    assert replies[0]["text"].startswith("Water on the road. More than one place is called NARAYANA, and I cannot tell which you mean.")


@pytest.mark.parametrize("why, places, starts", [
    ("NO_PLACE", [], "Accident, but I did not catch where. Share the exact spot as a location pin"),
    ("AREA", [{"name": "Kukatpally"}], "Accident in Kukatpally. That is a whole area. Share the exact spot as a location pin"),
    ("ROAD", [{"name": "Outer Ring Road"}], "Accident on Outer Ring Road. A road is too long to mark from its name. Share the exact spot"),
    ("ROAD", [{"name": "Tank Bund Road"}], "Accident on Tank Bund Road. A road is too long to mark from its name"),
    ("NO_ROAD", [{"name": "Hussain Sagar"}], "Accident at Hussain Sagar, but I cannot place that on a road. Share the exact spot")])
def test_no_place_an_area_a_road_and_a_place_off_the_road_ask_for_a_pin_and_keep_the_kind(notes_on, why, places, starts):
    state, replies, effects = asked(why, places, "ACCIDENT")
    assert state["step"] == "NOTE_PIN" and effects == [] and replies[0]["type"] == "ask_location"
    assert replies[0]["text"].startswith(starts) and replies[0]["text"].endswith("Send CANCEL to go back.")
    assert ("another voice note naming a landmark or junction" in replies[0]["text"]) == (why == "AREA")
    for m in (t("yes"), t("here"), b("note_yes_41")):                                            # a road or an area is never reported from its name
        assert chat.step(state, m, now=1010.0) == (state, replies, [])
    after, said, effects = chat.step(state, loc(17.4401, 78.3489), now=1010.0)
    assert effects == [{"do": "report", "kind": "ACCIDENT", "lat": 17.4401, "lng": 78.3489}] and said == []      # the pin says where: a report like any other
    assert after["step"] == "DONE" and "note" not in after["data"]


@pytest.mark.parametrize("why, kind, reply", [("NOT_THERE", "NOT_THERE", "NOTE_NOT_THERE"), ("UNKNOWN", "UNKNOWN", "NOTE_UNKNOWN"), ("MANY", "MANY", "NOTE_MANY"),
                                              ("PLACE", None, "NOTE_UNKNOWN")])
def test_a_note_that_reports_nothing_says_so(notes_on, why, kind, reply):
    state, replies, effects = asked(why, (FLYOVER,) if why == "PLACE" else (), kind)
    assert (state["step"], replies, effects) == ("DONE", [getattr(chat, reply)], []) and "note" not in state["data"]
    assert "nothing was reported" in chat.NOTE_NOT_THERE["text"] and "REPORT" in chat.NOTE_UNKNOWN["text"] and "REPORT" in chat.NOTE_MANY["text"]


def test_a_button_under_an_older_question_never_answers_the_open_one(notes_on):
    state, question, _ = asked(note=42)
    for old in (b("note_yes_41"), b("note_no_41"), b("note_1_41"), b("note_yes"), b("note_yes_")):
        assert chat.step(state, old, now=1010.0) == (state, [chat.NOTE_CLOSED, *question], []), old
    done, _, _ = run(HAPPY)
    for st in (done, {"step": "STOPPED", "data": dict(done["data"])}, {"step": "REPORT_KIND", "data": {**done["data"], "report": {"back": "DONE"}}}, None):
        after, replies, effects = chat.step(st, b("note_yes_41"), now=1010.0)                    # no question is open at all
        assert replies == [chat.NOTE_CLOSED] and effects == [] and after["step"] == (st or {"step": "NEW"})["step"]


def test_a_second_note_replaces_the_question_that_is_open(notes_on):
    state, question, _ = asked()
    after, replies, effects = chat.step(state, v(media="media-9"), now=1010.0)                   # the person records again, most likely to correct the first
    assert after["step"] == "DONE" and "note" not in after["data"] and replies == [chat.NOTE_TAKEN] and effects[0]["media"] == "media-9"
    after, replies, effects = chat.step(state, understood("PLACE", "ACCIDENT", [THREE[1]], note=43), now=1010.0)      # one sent earlier is heard only now
    assert after["data"]["note"]["id"] == 43 and replies[0]["text"] == "Accident at Paradise. Report it?" and effects == []
    after, replies, effects = chat.step(state, understood("UNKNOWN", "UNKNOWN", note=43), now=1010.0)
    assert after["step"] == "DONE" and "note" not in after["data"] and replies == [chat.NOTE_UNKNOWN]
    for refused, why in ((v(recorded=False), chat.NOTE_NOT_RECORDED), (v(seconds=31), chat.NOTE_TOO_LONG)):      # a note that cannot be used leaves the question open
        assert chat.step(state, refused, now=1010.0) == (state, [why, *question], [])


def test_what_was_understood_is_not_used_when_the_person_has_moved_on(notes_on):
    done, _, _ = run(HAPPY)
    kind, _, _ = chat.step(done, t("REPORT"))
    assert chat.step(kind, understood("PLACE", places=[FLYOVER]), now=1000.0) == (kind, [chat.NOTE_MID_REPORT, chat.ASK_REPORT_KIND], [])
    pin, _, _ = chat.step(kind, b("rep_water"))
    assert chat.step(pin, understood("PLACE", places=[FLYOVER]), now=1000.0) == (pin, [chat.NOTE_MID_REPORT, chat.ASK_REPORT_PIN], [])
    stopped, _, _ = chat.step(done, t("STOP"))
    state, replies, effects = chat.step(stopped, understood("PLACE", places=[FLYOVER]), now=1000.0)
    assert state == stopped and effects == [] and replies[0]["text"] == "Alerts are off, so your voice note was not used. Send START to turn them back on."
    again, _, _ = chat.step(done, t("RESET"))
    state, replies, effects = chat.step(again, understood("PLACE", places=[FLYOVER]), now=1000.0)
    assert state == again and effects == [] and replies[0]["text"] == "Your voice note was not used, because your route is not set up yet. You are a few answers away."


def test_stop_delete_and_report_mean_what_they_always_mean_while_a_question_is_open(notes_on):
    for q in (asked(), asked("PICK", THREE), asked("ROAD", [{"name": "Outer Ring Road"}])):
        state = q[0]
        stop, _, effects = chat.step(state, t("STOP"), now=1010.0)
        assert stop["step"] == "STOPPED" and effects == [{"do": "stop"}] and "note" not in stop["data"]
        gone, _, effects = chat.step(state, t("DELETE"), now=1010.0)
        assert gone == {"step": "NEW", "data": {}} and effects == [{"do": "delete"}]
        rep, replies, effects = chat.step(state, t("REPORT"), now=1010.0)
        assert rep["step"] == "REPORT_KIND" and "note" not in rep["data"] and replies == [chat.ASK_REPORT_KIND] and effects == []


def test_the_questions_about_a_note_fit_the_channels_limits(notes_on):
    long = [{"name": "Nizams Institute of Medical Sciences Hospital (NIMS) " * 3, "lat": 17.4, "lng": 78.4, "road": "Punjagutta Main Road " * 4}] * 1
    for q in (asked(places=long), asked("PICK", [dict(long[0], road=f"Road {i}") for i in range(3)]), asked("ROAD", [{"name": long[0]["name"]}])):
        r = q[1][0]
        assert len(r["text"]) <= 1024
        assert r["type"] == "ask_location" or (len(r["buttons"]) <= 3 and all(len(title) <= 20 and len(i) <= 64 for i, title in r["buttons"]))
