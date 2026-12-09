"""The voice note sheet and its scorer (no database, no speech service).

The sheet is how a speech service is judged for chat voice notes: what a rider says, and what it must become. These
tests hold the sheet to its own rules, hold the scorer's reading of a sentence to the live route page's, and check the
arithmetic. The score itself needs recordings, a service and a database: scripts/voice_note_score.py.
"""
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import voice_note_score as vs  # noqa: E402

WORDS, NOTS = vs.page_words()
CHARMINAR = vs.Note("en01", "en", "Water logging near Charminar.", "WATER", "Charminar", 17.3616, 78.4747, 800, "what and where")
HERE = vs.Note("en10", "en", "Water on the road here.", "WATER", "", None, None, None, "what only")
CLEAR = vs.Note("en12", "en", "No water at Charminar now.", "NONE", "", None, None, None, "not there")


def place(name, lat, lng):
    return {"canonical": name, "feature_class": "LANDMARK", "clat": lat, "clng": lng}


def heard(*texts):
    return vs.heard(list(texts), WORDS, NOTS)


def ogg_page(granule):
    return b"OggS\x00\x00" + struct.pack("<q", granule) + b"\x00" * 13


def test_the_sheet_has_fifteen_notes_a_language_and_every_kind_in_each():
    notes = vs.load()
    assert len(notes) == 48 and len({n.id for n in notes}) == 48
    for lang in ("en", "te", "hi"):
        mine = [n for n in notes if n.language == lang]
        assert len(mine) == 15 and {n.kind for n in mine} == {"WATER", "CLOSED", "ACCIDENT", "NONE"}
        assert sum(1 for n in mine if n.place) == 10 and sum(1 for n in mine if n.group == "what only") == 2
    assert sum(1 for n in notes if n.language == "mix") == 3
    assert all(17.20 <= n.lat <= 17.65 and 78.20 <= n.lng <= 78.75 for n in notes if n.place)       # the import's bounding box


def test_a_sheet_with_a_repeated_note_an_unknown_kind_or_half_a_place_is_refused(tmp_path):
    head = "id,language,say,kind,place,lat,lng,within_m,group\n"
    for bad in ("a,en,Water here.,WATER,,,,,g\na,en,Water here.,WATER,,,,,g\n",                  # the same id twice
                "a,en,Water here.,SMOKE,,,,,g\n", "a,fr,Water here.,WATER,,,,,g\n", "a,en, ,WATER,,,,,g\n",
                "a,en,Water at X.,WATER,X,17.4,,800,g\n", "a,en,Water at X.,WATER,,17.4,78.4,800,g\n",   # a place needs its point and distance, and the reverse
                "a,en,Water at X.,WATER,X,17.4,78.4,0,g\n", "a,en,No water at X.,NONE,X,17.4,78.4,800,g\n"):
        p = tmp_path / "bad.csv"
        p.write_text(head + bad, encoding="utf-8")
        with pytest.raises(ValueError):
            vs.load(p)


def test_the_report_words_come_from_the_live_route_page():
    assert set(WORDS) == {"WATER", "CLOSED", "ACCIDENT"}
    assert "water" in WORDS["WATER"] and "నీళ్లు" in WORDS["WATER"] and "पानी" in WORDS["WATER"]
    assert "road closed" in WORDS["CLOSED"] and "యాక్సిడెంట్" in WORDS["ACCIDENT"] and "हादसा" in WORDS["ACCIDENT"]
    assert "no" in NOTS and "లేవు" in NOTS and "नहीं" in NOTS


def test_every_sentence_on_the_sheet_heard_perfectly_becomes_what_the_sheet_expects():
    wrong = [(n.id, vs.heard([n.say], WORDS, NOTS)) for n in vs.load() if not vs.kind_right(n, vs.heard([n.say], WORDS, NOTS))]
    assert wrong == []


def test_a_sentence_means_what_it_means_on_the_page():
    assert heard("there is water on the road") == "WATER" and heard("రోడ్డు మూసేశారు") == "CLOSED" and heard("एक्सीडेंट हुआ है") == "ACCIDENT"
    assert heard("no water") == "NOT_THERE" and heard("water cleared") == "NOT_THERE" and heard("पानी नहीं है") == "NOT_THERE"
    assert heard("accident and water") == "MANY" and heard("water", "accident") == "MANY"          # one sentence, or two guesses that disagree
    assert heard("my husband is late") == "UNKNOWN" and heard("") == "UNKNOWN" and heard() == "UNKNOWN"      # "band" is not in "husband"
    assert heard("Road  CLOSED!") == "CLOSED" and heard("నీళ్‌లు") == "WATER"                   # case, punctuation and the invisible joiner
    assert vs.kind_right(CHARMINAR, "WATER") and not vs.kind_right(CHARMINAR, "CLOSED") and not vs.kind_right(CHARMINAR, "UNKNOWN")
    assert all(vs.kind_right(CLEAR, got) for got in ("UNKNOWN", "NOT_THERE", "MANY")) and not vs.kind_right(CLEAR, "WATER")


def test_what_is_left_of_a_sentence_is_where():
    assert vs.remainder("Water logging near Charminar.", WORDS, NOTS) == ["near", "charminar"]
    assert vs.remainder("Road closed at Biodiversity junction", WORDS, NOTS) == ["at", "biodiversity", "junction"]      # "road closed" goes whole, not just "closed"
    assert vs.remainder("చార్మినార్ దగ్గర నీళ్లు లేవు", WORDS, NOTS) == ["చార్మినార్", "దగ్గర"]
    assert vs.remainder("water", WORDS, NOTS) == [] and vs.remainder("", WORDS, NOTS) == []


def test_every_run_of_up_to_four_words_is_tried_longest_first():
    assert vs.phrases(["a", "b", "c"]) == ["a b c", "a b", "b c", "a", "b", "c"]
    assert vs.phrases(["a", "b", "c", "d", "e"])[:2] == ["a b c d", "b c d e"] and vs.phrases(["a", "a"]) == ["a a", "a"] and vs.phrases([]) == []


def test_a_place_is_found_by_the_whole_sentence_or_only_by_a_phrase_of_it():
    index = {"near charminar": [], "charminar": [place("Charminar", 17.3617, 78.4746)], "near": [place("Nearby Stores", 17.50, 78.30)]}
    asked: list[str] = []

    def suggest(text):
        asked.append(text)
        return index.get(text, [])

    assert vs.place_ranks(CHARMINAR, ["Water logging near Charminar."], WORDS, NOTS, suggest) == (None, 1)
    assert asked == ["near charminar", "near charminar", "near", "charminar"]

    def second(text):
        return [place("Charminar Road", 17.50, 78.30), place("Charminar", 17.3617, 78.4746)] if "charminar" in text else []

    def fourth(text):
        return [place("x", 17.5, 78.3)] * 3 + [place("Charminar", 17.3617, 78.4746)]

    assert vs.place_ranks(CHARMINAR, ["water near charminar"], WORDS, NOTS, second) == (2, 2)
    assert vs.place_ranks(CHARMINAR, ["water charminar"], WORDS, NOTS, fourth) == (None, None)      # a person is offered three
    assert vs.place_ranks(CHARMINAR, ["water"], WORDS, NOTS, suggest) == (None, None) and vs.place_ranks(CHARMINAR, [], WORDS, NOTS, suggest) == (None, None)


def test_the_score_counts_each_recording_and_asks_the_index_once_for_the_same_words():
    calls: list[str] = []

    def suggest(text):
        calls.append(text)
        return [place("Charminar", 17.3617, 78.4746)] if text == "charminar" else []

    results = vs.score([CHARMINAR, HERE, CLEAR], {"en01": [["water charminar"], ["road closed charminar"]], "en10": [["water here"]], "en12": [["water at charminar"]]},
                       WORDS, NOTS, suggest)
    assert [(r["note"].id, r["got"], r["kind_ok"], r["whole"], r["phrase"]) for r in results] == [
        ("en01", "WATER", True, 1, 1), ("en01", "CLOSED", False, 1, 1), ("en10", "WATER", True, None, None), ("en12", "WATER", False, None, None)]
    assert calls == ["charminar"]                                                                   # asked once; notes without a place never ask
    t = vs.tally(results)
    assert t["all"] == {"n": 4, "kind": 2, "placed": 2, "whole1": 2, "whole3": 2, "phrase1": 2, "phrase3": 2} and t["en"] == t["all"]


def test_the_report_names_what_was_misheard_and_what_was_not_found():
    results = [{"note": CHARMINAR, "texts": ["what a longing near char minar"], "got": "UNKNOWN", "kind_ok": False, "whole": None, "phrase": None},
               {"note": HERE, "texts": ["water on the road here"], "got": "WATER", "kind_ok": True, "whole": None, "phrase": None}]
    text = vs.report({"sarvam:translit": results}, {"sarvam:translit": {"notes": 2, "wait_s": 1.4, "rs_per_note": 0.0572}}, "2026-12-09")
    assert "## sarvam:translit, 2 recordings, 1.4 s to answer (middle value), Rs 0.06 a note" in text
    assert "| en | 2 | 1 | 1 | 0 | 0 | 0 | 0 |" in text and "| All | 2 | 1 | 1 | 0 | 0 | 0 | 0 |" in text
    assert 'Kind wrong (1): en01 heard as UNKNOWN: "what a longing near char minar"' in text
    assert 'Place not found by any phrase (1): en01 (Charminar): "what a longing near char minar"' in text
    assert "## as written\n" in vs.report({"as written": results}, {}, "2026-12-09")


def test_the_length_of_a_voice_note_is_read_from_the_file():
    assert vs.audio_seconds(ogg_page(0) + b"OpusHead" + ogg_page(48000 * 7)) == 7.0                 # the last page carries the length
    assert vs.audio_seconds(ogg_page(0)) is None and vs.audio_seconds(b"OggS") is None
    wav = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 16 + struct.pack("<I", 16000) + b"\x00" * 12 + b"\x00" * 32000
    assert vs.audio_seconds(wav) == 2.0 and vs.audio_seconds(b"ID3 an mp3") is None and vs.audio_seconds(b"") is None


def test_recordings_are_sent_once_and_a_failure_is_kept_not_hidden(tmp_path, monkeypatch):
    for rel in ("asha/desk/en01.ogg", "asha/road/en01.ogg", "ravi/desk/te01.opus", "ravi/desk/notes.txt"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(ogg_page(48000 * 6))
    assert [(k, n) for k, n, _ in vs.recordings(tmp_path)] == [("asha/desk/en01", "en01"), ("asha/road/en01", "en01"), ("ravi/desk/te01", "te01")]
    assert vs.recordings(tmp_path / "missing") == []
    sent: list[tuple[str, str]] = []

    def fake(data, name, mode, key, timeout=60.0):
        sent.append((name, mode))
        if name == "te01.opus" and mode == "translit":
            raise RuntimeError("503 from the service")
        return [f"heard {name} as {mode}"]

    monkeypatch.setattr(vs, "sarvam", fake)
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    store: dict = {}
    assert vs.transcribe("sarvam", tmp_path, store) == 9 and len(sent) == 9                         # three recordings, three ways of writing
    assert set(store) == {"sarvam:transcribe", "sarvam:translit", "sarvam:codemix"}
    one = store["sarvam:codemix"]["asha/road/en01"]
    assert (one["note"], one["texts"], one["seconds"]) == ("en01", ["heard en01.ogg as codemix"], 6.0) and one["wait_s"] >= 0
    failed = store["sarvam:translit"]["ravi/desk/te01"]
    assert failed["texts"] == [] and failed["error"] == "503 from the service"
    assert vs.transcribe("sarvam", tmp_path, store) == 0 and len(sent) == 9                         # nothing is sent, or paid for, twice
    assert vs.costs_of(store)["sarvam:codemix"]["rs_per_note"] == pytest.approx(6 / 60 * 0.49)
    monkeypatch.delenv("SARVAM_API_KEY")
    with pytest.raises(SystemExit):
        vs.transcribe("sarvam", tmp_path, {})
