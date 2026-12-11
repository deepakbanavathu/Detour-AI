"""What a voice note says (no database, no speech service): app/channels/voice_note.py.

The place index is a stand-in: each test states what the index answers for a phrase, in the shape gazetteer.suggest
returns (rank 0 a place's own whole name, 1 a name that starts with the phrase, 4 only a similar spelling; score 1.0 when
a stored form equals the phrase). The sentences are the sheet's (tests/data/voice_notes.csv), as written: recordings
heard by a speech service do not exist yet, and when they do the floor in tests/integration is recorded on them.
"""
import sys
from pathlib import Path

import pytest

from app.channels import voice_note as vn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import voice_note_score as vs  # noqa: E402

CHARMINAR = (17.3616, 78.4747)


def row(name, lat=17.40, lng=78.40, cls="LANDMARK", rank=0, score=1.0, gaz_id=None):
    return {"gaz_id": gaz_id or abs(hash((name, lat, lng, cls))) % 10 ** 6, "canonical": name, "feature_class": cls, "clat": lat, "clng": lng, "rank": rank, "score": score}


def index(answers: dict[str, list[dict]]):
    """-> (suggest, asked): the lookup to pass in, and the phrases it was asked, in order."""
    asked: list[str] = []

    def suggest(text: str) -> list[dict]:
        asked.append(text)
        return answers.get(text, [])

    return suggest, asked


def read(say: str, answers: dict[str, list[dict]]):
    suggest, asked = index(answers)
    return vn.understand([say], suggest), asked


def names(u) -> list[str]:
    return [p["name"] for p in u.places]


def test_the_report_words_are_the_live_route_pages_own():
    words, nots = vs.page_words()
    assert vn.WORDS == words and vn.NOT == nots                     # card.html is the first copy; a word added there must be added here


def test_every_sheet_sentence_gets_the_kind_the_page_rule_gives_it():
    words, nots = vs.page_words()
    notes = vs.load()
    assert [n.id for n in notes if vn.heard([n.say]) != vs.heard([n.say], words, nots)] == []
    assert [n.id for n in notes if not vs.kind_right(n, vn.heard([n.say]))] == []
    assert vn.heard(["water", "accident"]) == "MANY" and vn.heard(["my husband is late"]) == "UNKNOWN" and vn.heard([]) == "UNKNOWN"


@pytest.mark.parametrize("say, phrase, kind", [
    ("Water logging near Charminar.", "charminar", "WATER"),
    ("చార్మినార్ దగ్గర నీళ్లు నిలిచాయి.", "చార్మినార్", "WATER"),
    ("हुसैन सागर के पास जलभराव है।", "हुसैन सागर", "WATER"),
    ("सालार जंग म्यूज़ियम के पास रोड बंद है।", "सालार जंग म्यूज़ियम", "CLOSED"),
    ("సైబర్ టవర్స్ దగ్గర యాక్సిడెంట్ అయింది.", "సైబర్ టవర్స్", "ACCIDENT"),
    ("Cyber Towers daggara accident ayyindi.", "cyber towers", "ACCIDENT"),
    ("IKEA ke paas paani bhara hai.", "ikea", "WATER"),
])
def test_an_approved_word_and_a_place_the_index_knows_give_that_place_and_its_kind(say, phrase, kind):
    phrase = " ".join(vn.norm(phrase))                              # as the words reach the index: one form for each letter
    u, asked = read(say, {phrase: [row("The Place", *CHARMINAR, gaz_id=7)]})
    assert (u.why, u.kind) == ("PLACE", kind)
    assert u.places == ({"gaz_id": 7, "name": "The Place", "feature_class": "LANDMARK", "lat": CHARMINAR[0], "lng": CHARMINAR[1]},)
    assert asked == [phrase]                                        # the words beside the joining word, asked first and only


@pytest.mark.parametrize("say", ["No water at Charminar now.", "Tank Bund is not closed now.", "చార్మినార్ దగ్గర నీళ్లు లేవు.",
                                 "గోల్కొండ కోట దగ్గర నీళ్లు ఇప్పుడు లేవు.", "चारमीनार के पास पानी नहीं है।", "नेकलेस रोड अब बंद नहीं है।", "Charminar water cleared"])
def test_a_sentence_that_says_it_is_gone_reports_nothing_and_no_place_is_looked_up(say):
    u, asked = read(say, {"charminar": [row("Charminar")], "చార్మినార్": [row("Charminar")], "चारमीनार": [row("Charminar")]})
    assert u == vn.Understood("NOT_THERE") and asked == []


def test_no_approved_word_or_two_kinds_report_nothing_and_no_place_is_looked_up():
    u, asked = read("Heavy traffic near Durgam Cheruvu.", {"durgam cheruvu": [row("Durgam Cheruvu")]})
    assert u == vn.Understood("UNKNOWN") and asked == []
    u, asked = read("Accident and water logging near Charminar", {"charminar": [row("Charminar")]})
    assert u == vn.Understood("MANY") and asked == []
    assert vn.understand([], index({})[0]) == vn.Understood("UNKNOWN") and vn.understand([""], index({})[0]) == vn.Understood("UNKNOWN")


@pytest.mark.parametrize("say, kind", [("Water on the road here.", "WATER"), ("Accident here.", "ACCIDENT"), ("ఇక్కడ నీళ్లు ఉన్నాయి.", "WATER"),
                                       ("ఇక్కడ యాక్సిడెంట్ అయింది.", "ACCIDENT"), ("यहाँ पानी भरा है।", "WATER"), ("यहाँ रास्ता बंद है।", "CLOSED")])
def test_a_kind_with_no_place_keeps_the_kind_and_asks_the_index_nothing(say, kind):
    u, asked = read(say, {"road": [row("Road", cls="ROAD")], "here": [row("Here Mall")], "రోడ్డు": [row("Road No 1", cls="FLYOVER", rank=1, score=0.47)]})
    assert u == vn.Understood("NO_PLACE", kind) and asked == []     # "the road", "here" and their Telugu and Hindi forms name nothing


def test_a_place_the_index_does_not_know_keeps_the_kind_and_shows_nothing():
    u, asked = read("కేబీఆర్ పార్క్ దగ్గర వరద వచ్చింది.", {"పార్క్": [row("The Park", rank=1, score=0.55)]})
    assert u == vn.Understood("NO_PLACE", "WATER")
    assert asked == ["కేబీఆర్ పార్క్", "కేబీఆర్"]                      # "park" alone is never asked: it is in a hundred names


def test_a_whole_area_is_called_an_area_and_a_landmark_of_the_same_name_does_not_change_that():
    rows = [row("Madhapur", 17.4409, 78.3916, "AREA"), row("Madhapur", 17.4480, 78.3920), row("Madhapur PS Jn", 17.4400, 78.3950, "JUNCTION", rank=1, score=0.6)]
    u, _ = read("Water logging in Madhapur.", {"madhapur": rows})
    assert (u.why, u.kind, names(u)) == ("AREA", "WATER", ["Madhapur"]) and u.places[0]["feature_class"] == "AREA"
    u, _ = read("అమీర్‌పేట్ లో నీళ్లు ఉన్నాయి.", {"అమీర్పేట్": [row("Ameerpet", cls="AREA", rank=1, score=1.0)]})         # the invisible joiner is dropped, as the index drops it
    assert (u.why, names(u)) == ("AREA", ["Ameerpet"])


def test_two_or_three_places_of_one_name_are_offered_to_pick_from():
    rows = [row("Bawarchi", 17.30 + i * 0.02, 78.40, gaz_id=i + 1) for i in range(3)]
    u, _ = read("There is an accident at Bawarchi.", {"bawarchi": rows})
    assert (u.why, u.kind, [p["gaz_id"] for p in u.places]) == ("PICK", "ACCIDENT", [1, 2, 3])     # the index's own order: best known first
    u, _ = read("accident at Bawarchi", {"bawarchi": rows[:2]})
    assert (u.why, len(u.places)) == ("PICK", 2)


def test_a_name_more_than_three_places_share_does_not_say_where():
    chain = [row("KFC", 17.30 + i * 0.02, 78.40, gaz_id=i + 1) for i in range(8)]
    assert read("accident near KFC", {"kfc": chain})[0] == vn.Understood("NO_PLACE", "ACCIDENT")
    assert read("accident near KFC", {"kfc": chain[:4]})[0] == vn.Understood("NO_PLACE", "ACCIDENT")     # four is already too many to pick from
    u, asked = read("accident near KFC signal", {"kfc": [*chain, row("KFC", 17.45, 78.50, "SIGNAL", gaz_id=99)]})
    assert (u.why, [p["gaz_id"] for p in u.places]) == ("PLACE", [99])                             # unless what was said narrows it to one


def test_when_too_many_places_answer_the_ones_named_closest_to_what_was_said_are_kept():
    rows = [row("HITEC City", 17.447, 78.376, rank=4, gaz_id=1), row("HITEC City", 17.470, 78.360, rank=4, gaz_id=2),
            row("HITEC City Flyover", 17.452, 78.381, "FLYOVER", rank=4, gaz_id=3), row("HITEC City Road", 17.440, 78.390, "ROAD", rank=4, gaz_id=4)]
    u, _ = read("water logging at hitech city", {"hitech city": rows})
    assert (u.why, [p["gaz_id"] for p in u.places]) == ("PICK", [1, 2])                            # the flyover and the road only share its words


def test_a_name_is_all_that_was_said_beside_the_joining_word_apart_from_everyday_words():
    answers = {"raheja": [row("Raheja", cls="ROAD")], "mindspace": [row("Mindspace")], "kfc": [row("KFC")], "gachibowli": [row("Gachibowli", cls="AREA")]}
    u, asked = read("accident near Raheja Mindspace", answers)
    assert u == vn.Understood("NO_PLACE", "ACCIDENT") and asked == ["raheja mindspace"]            # half a name is somewhere else: a road called Raheja
    u, asked = read("accident near KFC Gachibowli", answers)
    assert u == vn.Understood("NO_PLACE", "ACCIDENT") and asked == ["kfc gachibowli"]
    u, asked = read("సికింద్రాబాద్ రైల్వే స్టేషన్ దగ్గర రోడ్ బ్లాక్ అయింది.", {"సికింద్రాబాద్": [row("Secunderabad", rank=1, score=1.0)]})
    assert names(u) == ["Secunderabad"] and asked == ["సికింద్రాబాద్ రైల్వే స్టేషన్", "సికింద్రాబాద్ రైల్వే", "సికింద్రాబాద్"]      # "railway station" is everyday


@pytest.mark.parametrize("say", ["water near the bus stop", "accident near my office", "road closed near the temple", "flood at the petrol pump",
                                 "traffic signal daggara accident ayyindi", "accident on the flyover", "మా ఇంటి దగ్గర నీళ్లు ఉన్నాయి", "ऑफिस के पास पानी भरा है"])
def test_an_everyday_word_is_not_a_place_though_the_index_holds_places_called_that(say):
    rows = [row("the everyday word")]
    u, asked = read(say, {k: rows for k in ("bus stop", "bus", "stop", "office", "my office", "temple", "petrol pump", "traffic signal", "flyover", "ఇంటి", "మా ఇంటి", "ऑफिस")})
    assert u.why == "NO_PLACE" and u.places == () and asked == []
    u, asked = read("water near Mehdipatnam bus stop", {"mehdipatnam bus stop": [row("Mehdipatnam Bus Stop")]})
    assert names(u) == ["Mehdipatnam Bus Stop"] and asked == ["mehdipatnam bus stop"]              # with a name, the same words are part of it


def test_a_road_is_named_and_never_offered_as_a_place():
    orr = [row("Outer Ring Road", 17.36, 78.33, "FLYOVER", gaz_id=1), row("Outer Ring Road", 17.24, 78.43, "ROAD", gaz_id=2)]
    u, _ = read("accident on ORR near exit 5", {"orr": orr})
    assert (u.why, u.kind, names(u)) == ("ROAD", "ACCIDENT", ["Outer Ring Road"]) and u.places[0]["feature_class"] == "ROAD"     # its bridges carry its name: they are the road too
    u, _ = read("There is a barricade on Tank Bund.", {"tank bund": [row("Tank Bund Road", 17.4172, 78.4812, "ROAD", rank=1, score=0.7)]})
    assert (u.why, u.kind, names(u)) == ("ROAD", "CLOSED", ["Tank Bund Road"])
    three = [row("Necklace Road", 17.42, 78.47, gaz_id=1), row("Necklace Road", 17.43, 78.46, "FLYOVER", gaz_id=2), row("Necklace Road", 17.426, 78.467, "ROAD", gaz_id=3)]
    assert read("water on Necklace Road", {"necklace road": three})[0].why == "ROAD"
    close = [row("Outer Ring Road", 17.3600, 78.3300, "FLYOVER", gaz_id=1), row("Outer Ring Road", 17.3601, 78.3301, "ROAD", gaz_id=2)]
    assert read("accident on ORR", {"orr": close})[0].why == "ROAD"                               # also when the two rows are one spot


def test_a_landmark_is_still_offered_when_a_road_shares_its_words():
    mall = [row("Inorbit Mall Cyberabad", 17.4345, 78.3866, rank=1, score=0.7, gaz_id=1), row("Inorbit Mall Road", 17.4330, 78.3850, "ROAD", rank=1, score=0.7, gaz_id=2)]
    u, _ = read("There is water on the road at Inorbit Mall.", {"inorbit mall": mall})
    assert (u.why, names(u)) == ("PLACE", ["Inorbit Mall Cyberabad"])
    station = [row("Hyderabad Deccan", 17.392, 78.467, gaz_id=1), row("Nampally Station Road", 17.39, 78.47, "ROAD", gaz_id=2)]
    assert names(read("accident near nampally station", {"nampally station": station})[0]) == ["Hyderabad Deccan"]
    flyover = [row("Gachibowli Flyover", 17.44, 78.35, "FLYOVER", gaz_id=1), row("Gachibowli Road", 17.441, 78.36, "ROAD", gaz_id=2)]
    u, _ = read("accident on gachibowli flyover", {"gachibowli flyover": flyover})
    assert (u.why, names(u)) == ("PLACE", ["Gachibowli Flyover"])                                 # "flyover" was said: the flyover is meant


def test_a_place_a_road_is_named_after_is_offered_when_the_index_holds_exactly_one():
    """As the index answers "inorbit mall": the road named after the mall first (a stored short form of "Inorbit Mall
    Road"), the mall itself only as a name that starts with what was said."""
    road = row("Inorbit Mall Road", 17.4330, 78.3850, "ROAD", rank=1, score=1.0, gaz_id=2)
    mall = row("Inorbit Mall Cyberabad", 17.4345, 78.3866, rank=1, score=0.57, gaz_id=1)
    u, _ = read("There is water on the road at Inorbit Mall.", {"inorbit mall": [mall, road]})
    assert (u.why, names(u)) == ("PLACE", ["Inorbit Mall Cyberabad"])
    u, _ = read("There is water on the road at Inorbit Mall.", {"inorbit mall": [road]})
    assert (u.why, names(u)) == ("ROAD", ["Inorbit Mall Road"])                                  # the index holds no mall: the road stands, and the pin is asked for
    several = [row("ECIL Junction", 17.47, 78.57, "ROAD", rank=1, score=1.0, gaz_id=1), row("ECIL Guest House", 17.48, 78.56, rank=1, score=0.29, gaz_id=2),
               row("ecil post office", 17.46, 78.58, rank=1, score=0.29, gaz_id=3)]
    u, _ = read("accident near ECIL", {"ecil": several})
    assert (u.why, names(u)) == ("ROAD", ["ECIL Junction"])                                      # two places only start with the word: neither is offered
    own = row("Tank Bund Road", 17.4172, 78.4812, "ROAD", rank=0, score=1.0, gaz_id=1)
    park = row("Tank Bund Park", 17.42, 78.48, rank=1, score=0.7, gaz_id=2)
    u, _ = read("There is a barricade on Tank Bund.", {"tank bund": [own, park]})
    assert (u.why, names(u)) == ("ROAD", ["Tank Bund Road"])                                     # the road's own name: nothing weaker is looked at


def test_rows_of_one_place_are_shown_once():
    rows = [row("Charminar", *CHARMINAR, rank=1, score=1.0, gaz_id=1), row("Charminar (u/c)", CHARMINAR[0] + 0.001, CHARMINAR[1], rank=1, score=1.0, gaz_id=2)]
    u, _ = read("చార్మినార్ దగ్గర నీళ్లు నిలిచాయి.", {"చార్మినార్": rows})
    assert (u.why, names(u)) == ("PLACE", ["Charminar"])                                           # 110 m apart: one place to a rider
    rows[1]["clat"] = CHARMINAR[0] + 0.004
    u, _ = read("చార్మినార్ దగ్గర నీళ్లు నిలిచాయి.", {"చార్మినార్": rows})
    assert (u.why, names(u)) == ("PICK", ["Charminar", "Charminar (u/c)"])                         # 440 m apart: the person says which


def test_a_word_for_the_sort_of_place_picks_that_sort():
    rows = [row("Paradise", 17.44, 78.48, gaz_id=1), row("Paradise", 17.50, 78.30, gaz_id=2), row("Paradise", 17.4418, 78.4870, "SIGNAL", gaz_id=3)]
    u, asked = read("There is an accident at Paradise signal.", {"paradise": rows})
    assert (u.why, [p["gaz_id"] for p in u.places]) == ("PLACE", [3]) and asked == ["paradise signal", "paradise"]
    many = [*(row("Paradise", 17.30 + i * 0.02, 78.40, gaz_id=10 + i) for i in range(6)), rows[2]]
    u, _ = read("accident at Paradise signal", {"paradise": many})
    assert (u.why, [p["gaz_id"] for p in u.places]) == ("PLACE", [3])                              # seven places are called Paradise; one is a signal
    assert read("accident at Paradise", {"paradise": many})[0] == vn.Understood("NO_PLACE", "ACCIDENT")
    u, _ = read("Road closed at Biodiversity junction.", {"biodiversity": [row("Biodiversity Park", rank=1, score=0.72)]})
    assert (u.why, u.kind, names(u)) == ("PLACE", "CLOSED", ["Biodiversity Park"])                 # no junction of that name: what the index has is offered


def test_the_strongest_reading_of_a_name_wins():
    own = row("Charminar", *CHARMINAR, gaz_id=1)
    short = row("Charminar Chowrasta", 17.37, 78.48, "JUNCTION", rank=1, score=1.0, gaz_id=2)
    close = row("Charminar Bus Station", 17.38, 78.49, rank=1, score=0.7, gaz_id=3)
    assert names(read("water near Charminar", {"charminar": [own, short, close]})[0]) == ["Charminar"]                         # a place's own whole name
    assert names(read("water near Charminar", {"charminar": [close, short]})[0]) == ["Charminar Chowrasta"]                        # then a stored short form
    assert names(read("water near Charminar", {"charminar": [close]})[0]) == ["Charminar Bus Station"]                        # then a close spelling


def test_a_close_spelling_is_taken_at_the_place_indexs_own_bar_and_nothing_below_it():
    from app import gazetteer
    assert vn.CLOSE_SPELLING == gazetteer.RESOLVE_MIN_SCORE
    u, _ = read("चारमीनार के पास पानी भरा है।", {"चारमीनार": [row("Charminar", rank=4, score=0.64)]})
    assert (u.why, names(u)) == ("PLACE", ["Charminar"])
    u, _ = read("ట్యాంక్ బండ్ మీద రోడ్డు బంద్ చేశారు.", {"ట్యాంక్ బండ్": [row("Bandhan Bank", rank=4, score=0.47)], "ట్యాంక్": [row("Masab Tank", cls="AREA", rank=2, score=0.58)]})
    assert u == vn.Understood("NO_PLACE", "CLOSED")                 # a bank that sounds a little like Tank Bund is not shown


def test_a_name_that_only_starts_a_places_name_counts_when_it_is_all_that_was_said_beside_the_joining_word():
    starts = [row("Inorbit Mall Cyberabad", rank=1, score=0.59)]
    u, _ = read("ఇనార్బిట్ మాల్ దగ్గర రోడ్డు మీద నీళ్లు ఉన్నాయి.", {"ఇనార్బిట్ మాల్": starts})
    assert (u.why, names(u)) == ("PLACE", ["Inorbit Mall Cyberabad"])
    assert read("ఇనార్బిట్ మాల్ నీళ్లు", {"ఇనార్బిట్ మాల్": starts})[0] == vn.Understood("NO_PLACE", "WATER")          # no joining word: only a whole name or a close spelling
    assert read("Inorbit signal daggara neellu", {"inorbit": starts})[0] == vn.Understood("NO_PLACE", "WATER")                                  # part of what was said
    assert read("KB daggara neellu", {"kb": [row("KBR Park", rank=1, score=0.4)]})[0] == vn.Understood("NO_PLACE", "WATER")                      # too short to start a name


def test_a_road_word_inside_a_report_phrase_can_still_end_the_name():
    u, asked = read("नेकलेस रोड बंद है।", {"नेकलेस रोड": [row("Necklace Road", cls="ROAD")]})
    assert (u.why, u.kind, names(u)) == ("ROAD", "CLOSED", ["Necklace Road"]) and asked == ["नेकलेस रोड"]
    u, asked = read("Tank Bund road closed", {"tank bund road": [row("Tank Bund Road", cls="ROAD")]})
    assert (u.why, names(u)) == ("ROAD", ["Tank Bund Road"])
    u, asked = read("Road closed at Biodiversity junction.", {})
    assert u == vn.Understood("NO_PLACE", "CLOSED") and asked == ["biodiversity junction", "biodiversity"]      # "road" and "junction" alone are never asked


def test_the_words_beside_a_joining_word_are_asked_before_the_rest_and_fillers_never():
    u, asked = read("There is water on the road at Inorbit Mall.", {"inorbit mall": [row("Inorbit Mall Cyberabad", rank=1, score=1.0)]})
    assert (u.why, names(u)) == ("PLACE", ["Inorbit Mall Cyberabad"]) and asked == ["inorbit mall"]
    u, asked = read("Gachibowli signal accident near Cyber Towers", {"cyber towers": [row("Cyber Towers")], "gachibowli signal": [row("Gachibowli", cls="SIGNAL")]})
    assert names(u) == ["Cyber Towers"] and asked == ["cyber towers"]


def test_a_second_reading_from_the_service_is_used_when_the_first_names_no_place():
    suggest, asked = index({"charminar": [row("Charminar")]})
    u = vn.understand(["water near char me nor", "water near Charminar"], suggest)
    assert (u.why, u.kind, names(u)) == ("PLACE", "WATER", ["Charminar"])


def test_a_long_ramble_asks_the_index_nothing_and_many_names_a_bounded_number_of_times():
    suggest, asked = index({})
    u = vn.understand(["water " + " ".join(f"word{i}" for i in range(80))], suggest)
    assert u == vn.Understood("NO_PLACE", "WATER") and asked == []                                 # eighty words in a row are not a name
    u = vn.understand(["water " + " ".join(f"near place{i}" for i in range(80))], suggest)
    assert u == vn.Understood("NO_PLACE", "WATER") and len(asked) == vn.MAX_LOOKUPS


def test_the_reading_is_scored_and_a_worse_reading_is_named():
    notes = {n.id: n for n in vs.load()}
    pick = [notes[i] for i in ("en01", "en10", "en12", "en14", "te03")]
    answers = {"charminar": [row("Charminar", *CHARMINAR)], "madhapur": [row("Madhapur", 17.4409, 78.3916, "AREA")], "కేబీఆర్ పార్క్": [row("Some Park", 17.60, 78.60)]}
    results = vs.understood(pick, {n.id: [[n.say]] for n in pick}, index(answers)[0])
    assert [(r["note"].id, r["why"], r["right"], r["first"], r["wrong"]) for r in results] == [
        ("en01", "PLACE", True, True, False), ("en10", "NO_PLACE", True, False, False), ("en12", "NOT_THERE", True, False, False),
        ("en14", "AREA", True, False, False), ("te03", "PLACE", False, False, True)]             # a place 20 km from KBR Park is a wrong place shown
    t = vs.read_tally(results)
    assert t["all"] == {"n": 5, "kind": 5, "named": 2, "first": 1, "offered": 1, "rest": 3, "rest_ok": 3, "wrong": 1}
    assert t["te"] == {"n": 1, "kind": 1, "named": 1, "first": 0, "offered": 0, "rest": 0, "rest_ok": 0, "wrong": 1}
    assert vs.below(t, t) == []
    better = {k: dict(v) for k, v in t.items()}
    better["all"].update(first=2, offered=2, wrong=0)
    assert vs.below(t, better) == ["all: first was 2, now 1", "all: offered was 2, now 1", "all: wrong places offered was 0, now 1"]
    assert vs.below({"all": {**t["all"], "n": 6}}, {"all": t["all"]}) == ["all: the floor was recorded on 5 notes and this run has 6; record the floor again"]
    text = vs.report({"as written": []}, {}, "2026-12-10", {"as written": results})
    assert "| All | 5 | 5 | 2 | 1 | 1 | 3 | 3 | 1 |" in text
