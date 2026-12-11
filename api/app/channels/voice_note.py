"""What a voice note says: one kind of report and the place it names, or the reason there is none.

Pure: no network, no database, no clock. The caller passes `suggest`, the place index's own lookup
(gazetteer.suggest), so the same words and the same index always give the same answer.

The kind is read by the rule of the live route page (static/card.html, `heard`): an approved word makes a report, a
"not there" word stops it, two kinds make none. The place is new here. A rider marks it with a joining word, "near
Charminar", "Charminar daggara", "Charminar ke paas", so the words on the place side of that word are looked up first.
A name is taken only when the index holds it: as a place's whole name, as a short or other-script form of one, or
spelt closely enough; and only when it is all that was said there, apart from everyday words such as "signal" or
"bus stop". A name that more than three places share says nothing about where. On anything weaker the answer is
"no place", and the person is asked for a pin. A road ("Tank Bund", "ORR") is named and still not placed: its point in
the index is the middle of its length, which can be kilometres from what the person saw, so the pin is asked for.

The joining, filler and road words below are a draft (plan decision N11): they wait for the Telugu and Hindi speakers.
"""
from __future__ import annotations

import math
import unicodedata
from difflib import SequenceMatcher
from dataclasses import dataclass
from typing import Callable

# The approved report words: a second copy of VOICE_WORDS and VOICE_NOT in static/card.html, which stays the first.
# tests/test_voice_note.py reads the page and fails when the two differ.
WORDS = {
    "WATER": ["water", "waterlogging", "water logging", "flood", "flooded", "flooding", "నీళ్లు", "నీళ్ళు", "నీరు", "వరద", "neellu", "neeru", "पानी", "जलभराव", "बाढ़", "paani", "pani"],
    "CLOSED": ["road closed", "closed", "road block", "blocked", "barricade", "మూసేశారు", "మూసివేశారు", "బంద్", "బ్లాక్", "bandh", "बंद", "रास्ता बंद", "रोड बंद", "band"],
    "ACCIDENT": ["accident", "crash", "collision", "యాక్సిడెంట్", "ప్రమాదం", "एक्सीडेंट", "दुर्घटना", "हादसा"],
}
NOT = ["no", "not", "clear", "cleared", "gone", "open", "opened", "లేదు", "లేవు", "తీసేశారు", "नहीं", "साफ", "खुल गया"]

# Joining words. BEFORE: the place follows ("near Charminar"). AFTER: the place comes first ("Charminar daggara").
BEFORE = ["near", "at", "in", "on", "opposite", "beside", "behind", "outside", "under", "before", "after", "in front of", "next to", "close to"]
AFTER = ["దగ్గర", "వద్ద", "లో", "మీద", "పక్కన", "ముందు", "ఎదురుగా", "కింద", "వెనుక",
         "daggara", "dhaggara", "vadda", "lo", "meeda", "pakkana", "mundu", "eduruga", "kinda", "venuka",
         "के पास", "के सामने", "के नीचे", "के आगे", "के पीछे", "पर", "पे", "में",
         "ke paas", "ke pas", "ke saamne", "ke samne", "ke neeche", "ke aage", "ke peeche", "par", "pe", "mein"]
# Words that carry neither a kind nor a place. They are dropped before the place is looked up.
FILLER = ["the", "a", "an", "is", "are", "was", "were", "there", "here", "now", "this", "that", "it", "has", "have", "been", "some", "very",
          "heavy", "lot", "and", "please", "just", "today", "again", "still", "happened", "got", "my", "our", "so", "much", "too", "big",
          "ఇక్కడ", "ఇప్పుడు", "ఉంది", "ఉన్నాయి", "అయింది", "వచ్చింది", "జరిగింది", "చేశారు", "నిలిచాయి", "నిలిచింది", "చాలా", "ఒక", "మా", "నా",
          "ikkada", "ippudu", "undi", "unnayi", "ayyindi", "ayindi", "vachindi", "jarigindi", "chesaru", "chala",
          "है", "हैं", "हुआ", "हुई", "हो", "गया", "गई", "भरा", "यहाँ", "यहां", "अब", "एक", "बहुत", "के", "का", "की", "से", "मेरे", "मेरा", "हमारे",
          "hai", "hain", "hua", "hui", "ho", "gaya", "gayi", "bhara", "yahan", "yaha", "ab", "ek", "bahut", "ke", "ka", "ki", "se"]
# Words many names are made of. Alone, or with each other, they name nothing ("the road", "the bus stop", "my office"):
# the index holds dozens of places called just that. With a name they are part of it ("Mehdipatnam bus stop"). Inside a
# report phrase ("road closed") they may still belong to the name before it ("Necklace Road closed").
COMMON = ["road", "rd", "roddu", "రోడ్డు", "రోడ్", "रोड", "सड़क", "रास्ता", "sadak", "rasta", "street", "lane", "main", "cross",
          "junction", "jn", "జంక్షన్", "जंक्शन", "signal", "సిగ్నల్", "सिग्नल", "flyover", "ఫ్లైఓవర్", "फ्लाईओवर", "bridge", "circle",
          "station", "స్టేషన్", "स्टेशन", "mall", "మాల్", "मॉल", "park", "పార్క్", "पार्क", "railway", "రైల్వే", "रेलवे", "x", "roads",
          "house", "home", "office", "shop", "store", "hall", "atm", "bank", "hospital", "school", "college", "temple", "church", "masjid", "mosque",
          "mandir", "gudi", "bus", "stop", "stand", "metro", "petrol", "pump", "bunk", "traffic", "police", "market", "hotel", "medical", "wine",
          "function", "kirana", "ఇల్లు", "ఇంటి", "ఆఫీస్", "గుడి", "స్కూల్", "హాస్పిటల్", "బస్", "స్టాప్", "మెట్రో", "పెట్రోల్", "బంక్",
          "घर", "ऑफिस", "दफ़्तर", "मंदिर", "स्कूल", "अस्पताल", "हॉस्पिटल", "बस", "स्टॉप", "मेट्रो", "पेट्रोल", "पंप"]
# A word that says what sort of place was meant: "Paradise signal" is the signal, not the restaurant of that name.
SORT = {("junction", "jn", "జంక్షన్", "जंक्शन", "signal", "సిగ్నల్", "सिग्नल", "circle"): ("JUNCTION", "SIGNAL"),
        ("flyover", "ఫ్లైఓవర్", "फ्लाईओवर", "bridge"): ("FLYOVER", "BRIDGE")}

KINDS = ("WATER", "CLOSED", "ACCIDENT")
CLOSE_SPELLING = 0.62          # the place index's own bar for "this text names this place" (gazetteer.RESOLVE_MIN_SCORE); a unit test holds the two equal
SAME_PLACE_M = 300.0           # two index rows this close are one place to a rider, as in gazetteer._collapse
# Two or three places of one name are offered to pick from. More than three share a name when it is an everyday word or
# a chain (measured on the index: Charminar 1, Madhapur 3, Tolichowki 2; KFC, Temple, SBI ATM, Ratnadeep 8 or more), so
# the name alone does not say where, and the person is asked for a pin.
MAX_PLACES = 3
NAME_LEAD = 0.08               # when too many places answer, those whose own name is this close to the closest are kept (the size of gazetteer.RESOLVE_MIN_LEAD)
MAX_WORDS = 6                  # words of the longest stretch tried as one name
MAX_LOOKUPS = 40               # questions one note may put to the place index; a note with many "near ..." ends in "send a pin", not in a slow answer
MIN_START = 4                  # letters before "a place's name starts with what was said" counts
# How far a named place's point may lie from a road, for the report made from it. Measured on the 12 places the sheet's
# sentences come to (tests/data/voice_note_baseline.json, road_m; roads are not among them, a road is never placed by
# its name): 10 lie within 98 m, the next is a park at 445 m and then a lake at 985 m. 150 m takes the 10 with room to
# spare; a park's or a lake's middle gets "send a pin".
NAMED_SNAP_M = 150.0

Suggest = Callable[[str], list[dict]]


@dataclass(frozen=True)
class Understood:
    """why: PLACE one place was named; PICK two or three could be meant; NO_PLACE a kind and no place the index can point to;
    AREA a whole area was named; ROAD a road was named (places holds it, for its name only: a road is not a point);
    NOT_THERE the thing is gone; UNKNOWN no approved word; MANY more than one kind."""
    why: str
    kind: str | None = None
    places: tuple[dict, ...] = ()          # each: gaz_id, name, feature_class, lat, lng


def norm(text: str) -> list[str]:
    """Whole words of any script, in lower case: the page's voiceText, as a list."""
    t = unicodedata.normalize("NFC", text or "").replace("‌", "").replace("‍", "").lower()
    return "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in t).split()


def _at(words: list[str], phrase: list[str]) -> list[int]:
    return [i for i in range(len(words) - len(phrase) + 1) if words[i:i + len(phrase)] == phrase] if phrase else []


def heard(texts: list[str]) -> str:
    """One kind of report, or why there is none: UNKNOWN, NOT_THERE, MANY. The same rule as `heard` in the page."""
    kinds: set[str] = set()
    no = many = False
    for t in texts:
        w = norm(t)
        here = [k for k, ws in WORDS.items() if any(_at(w, norm(x)) for x in ws)]
        if not here:
            continue
        no = no or any(_at(w, norm(x)) for x in NOT)
        many = many or len(here) > 1
        kinds.update(here)
    return "UNKNOWN" if not kinds else "NOT_THERE" if no else "MANY" if many or len(kinds) > 1 else next(iter(kinds))


_COMMON = {w for x in COMMON for w in norm(x)}
_FILLER = {w for x in FILLER for w in norm(x)}


def _runs(text: str) -> tuple[list[list[str]], list[list[str]]]:
    """-> (runs of words on the place side of a joining word, the other runs), each in the order said.
    Report words, "not there" words, joining words and fillers are not part of any run."""
    w = norm(text)
    mark: list[str | None] = [None] * len(w)

    def take(phrases: list[str], label: str, keep_common: bool = False) -> None:
        for p in sorted((norm(x) for x in phrases), key=len, reverse=True):
            for i in _at(w, p):
                if all(m is None for m in mark[i:i + len(p)]):
                    for j in range(i, i + len(p)):
                        mark[j] = None if keep_common and len(p) > 1 and w[j] in _COMMON else label

    take([x for ws in WORDS.values() for x in ws], "KIND", keep_common=True)
    take(NOT, "NOT")
    take(BEFORE, "BEFORE")
    take(AFTER, "AFTER")
    for i, x in enumerate(w):
        if mark[i] is None and x in _FILLER:
            mark[i] = "FILLER"
    seq = [(x, m) for x, m in zip(w, mark) if m != "FILLER"]
    marked: list[list[str]] = []
    others: list[list[str]] = []
    run: list[str] = []
    after_before = False                                    # the run being read follows "near", "at" ...
    for x, m in [*seq, ("", "END")]:
        if m is None:
            run.append(x)
            continue
        if run:
            (marked if after_before or m == "AFTER" else others).append(run)
            run = []
        after_before = m == "BEFORE"
    return marked, others


def _metres(a: dict, b: dict) -> float:
    return math.hypot((b["lat"] - a["lat"]) * 110540.0, (b["lng"] - a["lng"]) * 111320.0 * math.cos(math.radians((a["lat"] + b["lat"]) / 2)))


def _tiers(phrase: str, rows: list[dict], whole_marked_run: bool) -> list[list[dict]]:
    """The rows that count as "the index holds this name", one list per reading, strongest reading first."""
    readings = (lambda r: int(r["rank"]) == 0,                                      # a place's own whole name
                lambda r: float(r["score"]) >= 0.999,                               # a short form or another script's form of one
                lambda r: float(r["score"]) >= CLOSE_SPELLING,                      # spelt closely enough
                lambda r: whole_marked_run and len(phrase.replace(" ", "")) >= MIN_START and int(r["rank"]) == 1)   # all the rider said after "near", and a name starts with it
    return [got for got in ([r for r in rows if strong(r)] for strong in readings) if got]


def _as_place(r: dict) -> dict:
    return {"gaz_id": int(r["gaz_id"]), "name": r["canonical"], "feature_class": r["feature_class"], "lat": float(r["clat"]), "lng": float(r["clng"])}


def _offered(phrase: str, rows: list[dict], run: list[str]) -> tuple[list[dict], dict | None]:
    """One reading's rows -> (the places to offer, the road when a road answers and no place does).
    One area alone when the name is an area's. An empty list and no road: too many places share the name."""
    meant = {cls for ws, classes in SORT.items() if any(x in ws for x in run) for cls in classes}
    rows = [r for r in rows if r["feature_class"] in meant] or rows
    out: list[dict] = []
    for r in rows:
        p = _as_place(r)
        if all(_metres(p, o) > SAME_PLACE_M for o in out):
            out.append(p)
    if out[0]["feature_class"] == "AREA":                    # the index lists an area first among equals: the name is an area's
        return out[:1], None
    out = [p for p in out if p["feature_class"] != "AREA"]
    if len(out) > MAX_PLACES:                                # "HITEC City", its flyover and its road all answer to "hitech city"
        near = {p["gaz_id"]: SequenceMatcher(None, phrase, " ".join(norm(p["name"]))).ratio() for p in out}
        out = [p for p in out if near[p["gaz_id"]] >= max(near.values()) - NAME_LEAD]
    # A road is never offered as a place, and neither is a flyover or bridge row that carries the road's own name
    # ("Outer Ring Road" is in the index as a road and as its bridges).
    # GUARD VOICE-NOTE: a road is never placed by its name (ORR, Tank Bund); the pin is asked for
    roads = [r for r in rows if r["feature_class"] == "ROAD"]
    road_names = {tuple(norm(r["canonical"])) for r in roads}
    out = [p for p in out if p["feature_class"] != "ROAD" and tuple(norm(p["name"])) not in road_names]
    if roads and not out:
        return [], _as_place(roads[0])
    return (out if len(out) <= MAX_PLACES else []), None


def _place(run: list[str], suggest: Suggest, marked: bool) -> list[dict] | None:
    """The places one run of words names. One area alone when the name is an area's, one road alone when it is a
    road's, else one to three places. None when the index does not hold the name, or holds it too many times over.

    The name must be all that was said there, apart from everyday words: "Paradise signal" may be read as "Paradise",
    but "Raheja Mindspace" is never read as "Raheja" alone, which is a road somewhere else.

    A road: "Tank Bund" and "ORR" are roads' own names, and that is the end of it. "Inorbit Mall" is not a road's
    name, but a road is named after it ("Inorbit Mall Road") and answers first; then a weaker reading is taken when it
    comes to exactly one place, the mall itself, and otherwise the road stands."""
    for size in range(min(len(run), MAX_WORDS), 0, -1):
        for i in range(len(run) - size + 1):
            part = run[i:i + size]
            if all(x in _COMMON for x in part) or not all(x in _COMMON for x in run[:i] + run[i + size:]):
                continue
            phrase = " ".join(part)
            tiers = _tiers(phrase, suggest(phrase), marked and size == len(run))
            if not tiers:
                continue
            out, road = _offered(phrase, tiers[0], run)
            if road is None:
                if out:
                    return out
                continue
            if not any(int(r["rank"]) == 0 and r["feature_class"] == "ROAD" for r in tiers[0]):
                for weaker in tiers[1:]:
                    one, _ = _offered(phrase, weaker, run)
                    if len(one) == 1 and one[0]["feature_class"] != "AREA":
                        return one
            return [road]
    return None


def understand(texts: list[str], suggest: Suggest) -> Understood:
    """What the words of a voice note mean. `texts`: what the speech service heard, its first reading first.
    `suggest(text)` asks the place index and returns its rows (gaz_id, canonical, feature_class, clat, clng, rank, score)."""
    kind = heard(texts)
    if kind not in KINDS:
        return Understood(kind)
    asked: dict[str, list[dict]] = {}

    def ask(phrase: str) -> list[dict]:
        if phrase not in asked:
            asked[phrase] = suggest(phrase) if len(asked) < MAX_LOOKUPS else []
        return asked[phrase]

    for t in texts:
        marked, others = _runs(t)
        for run, is_marked in [*((r, True) for r in marked), *((r, False) for r in others)]:
            found = _place(run, ask, is_marked)
            if not found:
                continue
            sort = found[0]["feature_class"]
            why = sort if sort in ("AREA", "ROAD") else "PLACE" if len(found) == 1 else "PICK"
            return Understood(why, kind, tuple(found))
    return Understood("NO_PLACE", kind)
