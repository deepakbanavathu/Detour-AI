"""Score speech services on our own voice notes: did they hear what was wrong, and where?

The sheet (tests/data/voice_notes.csv) lists short sentences a rider might say in a chat voice note, in English, Telugu,
Hindi and a mix, each with the kind of report it should become (or NONE) and, where it names a place, that place's
point and distance, taken from the search answer sheet. People record them; each service under test turns the recordings
into words; this script counts, per service and language, how often the kind is right and the place is found.

Two place counts are kept, because they answer different questions:
  whole sentence   the words left once the report words are taken out, looked up as they are. What a rider gets with no
                   further work on our side.
  any phrase       the best of every run of one to four words. Whether the place was heard in a form search can find
                   at all, so the gap between the two is the work left for the step that reads a transcript.

Only the city's own place index is asked (gazetteer.suggest), as in scripts/search_score.py.

A third count is the server's own reading (app.channels.voice_note.understand): the place it would show the person, or
its reason for asking for a pin. That count has a recorded floor (tests/data/voice_note_baseline.json), as place search
has: a change to the words or the lookup must read at least as many notes right, and offer no more wrong places.

Recordings are people's voices: they live under data/voice_notes/, which git ignores, as
  data/voice_notes/<speaker>/<desk|road>/<note id>.<ogg|opus|wav|m4a|mp3>
and are sent only to the services each speaker agreed to. What a service heard is kept in
tests/data/voice_note_transcripts.json and holds no sound.

usage, beside a database with a place index:
  python scripts/voice_note_score.py --as-written                    the ceiling: every sentence heard perfectly
  SARVAM_API_KEY=... python scripts/voice_note_score.py --transcribe sarvam      send new recordings, keep the words
  SPEECH_BASE_URL=http://box:8000 python scripts/voice_note_score.py --transcribe local      a self-hosted model
  DATABASE_URL=postgresql://detour:...@127.0.0.1:5432/akrid_detourai python scripts/voice_note_score.py --out docs/VOICE_NOTE_SCORE.md
  python scripts/voice_note_score.py --write-baseline                record the server's reading as the new floor

The two adapters follow the services' documents and have not been run against a live account or a real box.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import struct
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHEET = ROOT / "tests" / "data" / "voice_notes.csv"
TRANSCRIPTS = ROOT / "tests" / "data" / "voice_note_transcripts.json"
BASELINE = ROOT / "tests" / "data" / "voice_note_baseline.json"
AS_WRITTEN = "as written"                         # every sentence of the sheet heard perfectly: the only floor until recordings exist
RECORDINGS = ROOT / "data" / "voice_notes"
CARD = ROOT / "api" / "app" / "static" / "card.html"       # the approved report words live in the live route page
KINDS = ("WATER", "CLOSED", "ACCIDENT")
LANGUAGES = ("en", "te", "hi", "mix")
MAX_PHRASE = 4                                    # words in the longest run tried as a place name
TOP = 3                                           # a person is offered at most three places to pick from
AUDIO = (".ogg", ".opus", ".oga", ".wav", ".m4a", ".mp3")
SARVAM_URL = "https://api.sarvam.ai/speech-to-text"
SARVAM_MODES = ("transcribe", "translit", "codemix")          # native script, Latin letters, English in Latin with the rest native
RS_PER_MINUTE = {"sarvam": 0.49, "local": 0.0}    # Sarvam's listed pay-as-you-go price, read 2026-12-09; a self-hosted model has no per-minute price


@dataclass(frozen=True)
class Note:
    id: str
    language: str
    say: str
    kind: str                                     # WATER, CLOSED, ACCIDENT, or NONE when nothing must be reported
    place: str                                    # '' when the sentence names no place
    lat: float | None
    lng: float | None
    within_m: float | None
    group: str


def load(path: Path = SHEET) -> list[Note]:
    with open(path, encoding="utf-8", newline="") as f:
        rows = [Note(r["id"], r["language"], r["say"], r["kind"], r["place"],
                     float(r["lat"]) if r["lat"] else None, float(r["lng"]) if r["lng"] else None,
                     float(r["within_m"]) if r["within_m"] else None, r["group"]) for r in csv.DictReader(f)]
    seen: set[str] = set()
    for n in rows:
        if not n.id or n.id in seen or not n.say.strip():
            raise ValueError(f"the sheet has an empty or repeated note: {n.id!r}")
        if n.kind not in (*KINDS, "NONE") or n.language not in LANGUAGES:
            raise ValueError(f"the sheet has an unknown kind or language for {n.id!r}")
        placed = (n.lat is not None, n.lng is not None, n.within_m is not None)
        if any(placed) != all(placed) or bool(n.place) != all(placed) or (n.within_m is not None and n.within_m <= 0):
            raise ValueError(f"the sheet needs a place with its point and distance, or none of them, for {n.id!r}")
        if n.kind == "NONE" and n.place:
            raise ValueError(f"a note that must report nothing cannot expect a place: {n.id!r}")
        seen.add(n.id)
    return rows


# ---------------------------------------------------------------- what a sentence means: the page's own rule, read from the page

def page_words(card: Path = CARD) -> tuple[dict[str, list[str]], list[str]]:
    """The approved report words and the "not there" words, read from the live route page so there is one list."""
    html = card.read_text(encoding="utf-8")
    block = re.search(r"const VOICE_WORDS = \{(.*?)\};", html, re.S)
    nots = re.search(r"const VOICE_NOT = (\[.*?\]);", html, re.S)
    if not block or not nots:
        raise ValueError(f"the report words were not found in {card.name}")
    words = {kind: json.loads(arr) for kind, arr in re.findall(r"(\w+):\s*(\[.*?\])", block.group(1), re.S)}
    if set(words) != set(KINDS):
        raise ValueError(f"expected words for {KINDS}, found {sorted(words)}")
    return words, json.loads(nots.group(1))


def norm(text: str) -> list[str]:
    """Whole words of any script, in lower case: the page's voiceText, as a list."""
    t = unicodedata.normalize("NFC", text or "").replace("‌", "").replace("‍", "").lower()
    return "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in t).split()


def _has(words: list[str], phrase: list[str]) -> bool:
    return any(words[i:i + len(phrase)] == phrase for i in range(len(words) - len(phrase) + 1))


def heard(texts: list[str], words: dict[str, list[str]], nots: list[str]) -> str:
    """One kind of report, or why there is none: UNKNOWN, NOT_THERE, MANY. The same rule as `heard` in the page."""
    kinds: set[str] = set()
    no = many = False
    for t in texts:
        w = norm(t)
        here = [k for k, ws in words.items() if any(_has(w, norm(x)) for x in ws)]
        if not here:
            continue
        no = no or any(_has(w, norm(x)) for x in nots)
        many = many or len(here) > 1
        kinds.update(here)
    return "UNKNOWN" if not kinds else "NOT_THERE" if no else "MANY" if many or len(kinds) > 1 else next(iter(kinds))


def kind_right(note: Note, got: str) -> bool:
    return got == note.kind if note.kind in KINDS else got not in KINDS


def remainder(text: str, words: dict[str, list[str]], nots: list[str]) -> list[str]:
    """The sentence without its report words and "not there" words, longest phrases taken out first."""
    w = norm(text)
    for phrase in sorted((norm(x) for ws in words.values() for x in ws), key=len, reverse=True):
        i = 0
        while phrase and i <= len(w) - len(phrase):
            if w[i:i + len(phrase)] == phrase:
                del w[i:i + len(phrase)]
            else:
                i += 1
    gone = {x for n in nots for x in norm(n)}
    return [x for x in w if x not in gone]


def phrases(words: list[str], longest: int = MAX_PHRASE) -> list[str]:
    """Every run of one to `longest` words, longest first, each once."""
    out: list[str] = []
    for size in range(min(longest, len(words)), 0, -1):
        for i in range(len(words) - size + 1):
            p = " ".join(words[i:i + size])
            if p not in out:
                out.append(p)
    return out


def metres(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    return math.hypot((lat2 - lat1) * 110540.0, (lng2 - lng1) * 111320.0 * math.cos(math.radians((lat1 + lat2) / 2)))


def rank_of(note: Note, suggestions: list[dict]) -> int | None:
    for i, s in enumerate(suggestions[:TOP], 1):
        if metres(note.lat, note.lng, float(s["clat"]), float(s["clng"])) <= note.within_m:
            return i
    return None


def place_ranks(note: Note, texts: list[str], words, nots, suggest) -> tuple[int | None, int | None]:
    """(whole sentence, any phrase): the position of the right place among the first three, or None. `suggest(text)` asks the index."""
    whole: list[int] = []
    best: list[int] = []
    for t in texts:
        rest = remainder(t, words, nots)
        if not rest:
            continue
        r = rank_of(note, suggest(" ".join(rest)))
        if r:
            whole.append(r)
        for p in phrases(rest):
            r = rank_of(note, suggest(p))
            if r:
                best.append(r)
                if r == 1:
                    break
    return (min(whole) if whole else None, min(best) if best else None)


# ---------------------------------------------------------------- counting and the report

def tally(results: list[dict]) -> dict[str, dict[str, int]]:
    """Per language and overall. A result: {note, kind_ok, whole, phrase}; the place counts are over notes that name a place."""
    out: dict[str, dict[str, int]] = {}
    for r in results:
        for key in (r["note"].language, "all"):
            t = out.setdefault(key, {"n": 0, "kind": 0, "placed": 0, "whole1": 0, "whole3": 0, "phrase1": 0, "phrase3": 0})
            t["n"] += 1
            t["kind"] += int(r["kind_ok"])
            if r["note"].place:
                t["placed"] += 1
                for name in ("whole", "phrase"):
                    t[f"{name}1"] += int(r[name] == 1)
                    t[f"{name}3"] += int(r[name] is not None)
    return out


def report(by_service: dict[str, list[dict]], costs: dict[str, dict], when: str, read: dict[str, list[dict]] | None = None) -> str:
    lines = ["# Voice note score", "",
             f"Scored on {when} against `tests/data/voice_notes.csv` by `scripts/voice_note_score.py`.",
             "Kind right: the sentence became the right kind of report, or none when none was meant.",
             "Place counts are over the notes that name a place; found means among the first three suggestions of the city's own place index, within the sheet's distance.",
             "Whole sentence: the words left after the report words, looked up as they are. Any phrase: the best run of one to four of those words.", ""]
    for service, results in by_service.items():
        t = tally(results)
        c = costs.get(service) or {}
        extra = "".join(f", {label}" for label in (
            f"{c['notes']} recordings" if c.get("notes") else "",
            f"{c['wait_s']:.1f} s to answer (middle value)" if c.get("wait_s") is not None else "",
            f"Rs {c['rs_per_note']:.2f} a note" if c.get("rs_per_note") is not None else "") if label)
        lines += [f"## {service}{extra}", "",
                  "| Language | Notes | Kind right | With a place | Whole sentence: first | in three | Any phrase: first | in three |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for g in [x for x in (*LANGUAGES, "all") if x in t]:
            x = t[g]
            lines.append(f"| {'All' if g == 'all' else g} | {x['n']} | {x['kind']} | {x['placed']} | {x['whole1']} | {x['whole3']} | {x['phrase1']} | {x['phrase3']} |")
        wrong = [r for r in results if not r["kind_ok"]]
        lost = [r for r in results if r["note"].place and r["phrase"] is None]
        lines += ["", f"Kind wrong ({len(wrong)}): " + ("; ".join(f"{r['note'].id} heard as {r['got']}: \"{r['texts'][0] if r['texts'] else ''}\"" for r in wrong) or "none"),
                  "", f"Place not found by any phrase ({len(lost)}): " + ("; ".join(f"{r['note'].id} ({r['note'].place}): \"{r['texts'][0] if r['texts'] else ''}\"" for r in lost) or "none"), ""]
        if read and service in read:
            lines += ["As the chat would read it (named: notes that say a landmark, junction or building; wrong: a place shown that was not the one said):", "",
                      "| Language | Notes | Kind right | Named | Offered first | Offered | Other notes | Ended right | Wrong place shown |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
            rt = read_tally(read[service])
            for g in [x for x in (*LANGUAGES, "all") if x in rt]:
                x = rt[g]
                lines.append(f"| {'All' if g == 'all' else g} | {x['n']} | {x['kind']} | {x['named']} | {x['first']} | {x['offered']} | {x['rest']} | {x['rest_ok']} | {x['wrong']} |")
            lines.append("")
    return "\n".join(lines)


def score(notes: list[Note], heard_by_note: dict[str, list[list[str]]], words, nots, suggest) -> list[dict]:
    """One result per recording of each note. `heard_by_note`: note id -> what was heard for each recording of it."""
    cache: dict[str, list[dict]] = {}

    def ask(text: str) -> list[dict]:
        if text not in cache:
            cache[text] = suggest(text)
        return cache[text]

    out = []
    for n in notes:
        for texts in heard_by_note.get(n.id, []):
            got = heard(texts, words, nots)
            whole, phrase = place_ranks(n, texts, words, nots, ask) if n.place else (None, None)
            out.append({"note": n, "texts": texts, "got": got, "kind_ok": kind_right(n, got), "whole": whole, "phrase": phrase})
    return out


# ---------------------------------------------------------------- the server's own reading, and its floor

def understood(notes: list[Note], heard_by_note: dict[str, list[list[str]]], suggest) -> list[dict]:
    """One result per recording of each note, read by the function the chat will use. `suggest(text)` asks the index.
    right: a named place is offered (or, when it is a road, named and the pin asked for), an area is called an area, a
    note with no place asks for a pin, a note that must report nothing reports nothing. wrong: a place is shown to the
    person and it is not the one they said."""
    sys.path.insert(0, str(ROOT / "api"))
    from app.channels import voice_note as vn
    cache: dict[str, list[dict]] = {}

    def ask(text: str) -> list[dict]:
        if text not in cache:
            cache[text] = suggest(text)
        return cache[text]

    out = []
    for n in notes:
        for texts in heard_by_note.get(n.id, []):
            u = vn.understand(texts, ask)
            near = [bool(n.place) and metres(n.lat, n.lng, p["lat"], p["lng"]) <= n.within_m for p in u.places]
            named = bool(n.place) and n.group != "area"
            right = (u.why in ("PLACE", "PICK", "ROAD") and any(near)) if named else (u.why == "AREA" and near[:1] == [True]) if n.place \
                else u.why == "NO_PLACE" if n.kind in KINDS else u.kind is None
            out.append({"note": n, "texts": texts, "why": u.why, "places": u.places, "kind_ok": kind_right(n, u.kind or u.why), "named": named,
                        "right": right, "first": named and near[:1] == [True], "wrong": bool(u.places) and not any(near)})
    return out


def read_tally(results: list[dict]) -> dict[str, dict[str, int]]:
    """Per language and overall. named: notes that say a landmark, junction or building; first: the first place offered
    is that one; offered: it is among the places offered; rest_ok: every other note ended as it should."""
    out: dict[str, dict[str, int]] = {}
    for r in results:
        for key in (r["note"].language, "all"):
            t = out.setdefault(key, {"n": 0, "kind": 0, "named": 0, "first": 0, "offered": 0, "rest": 0, "rest_ok": 0, "wrong": 0})
            t["n"] += 1
            t["kind"] += int(r["kind_ok"])
            t["named" if r["named"] else "rest"] += 1
            t["first"] += int(r["first"])
            t["offered" if r["named"] else "rest_ok"] += int(r["right"])
            t["wrong"] += int(r["wrong"])
    return out


def below(now: dict[str, dict[str, int]], floor: dict[str, dict[str, int]]) -> list[str]:
    """Where this reading is worse than the recorded floor. Empty when it is at least as good everywhere."""
    out = []
    for lang, was in floor.items():
        got = now.get(lang)
        if got is None or got["n"] != was["n"]:
            out.append(f"{lang}: the floor was recorded on {was['n']} notes and this run has {got['n'] if got else 0}; record the floor again")
            continue
        out += [f"{lang}: {k} was {was[k]}, now {got[k]}" for k in ("kind", "first", "offered", "rest_ok") if got[k] < was[k]]
        if got["wrong"] > was["wrong"]:
            out.append(f"{lang}: wrong places offered was {was['wrong']}, now {got['wrong']}")
    return out


def road_distances(c, results: list[dict]) -> list[dict]:
    """How far the point of each place the notes came to lies from the nearest road: what a snap distance must cover."""
    seen: dict[int, dict] = {}
    for r in results:
        for p in r["places"]:
            if p["feature_class"] in ("AREA", "ROAD") or p["gaz_id"] in seen:      # neither is put on a road by its name: the pin is asked for
                continue
            m = c.execute("""SELECT min(ST_Distance(e.geom::geography, q.pt::geography)) AS m
                             FROM (SELECT ST_SetSRID(ST_MakePoint(%s, %s), 4326) AS pt) q
                             JOIN net.edge e ON e.geom && ST_Expand(q.pt, 0.02)""", (p["lng"], p["lat"])).fetchone()["m"]
            seen[p["gaz_id"]] = {"name": p["name"], "feature_class": p["feature_class"], "road_m": None if m is None else round(float(m))}
    return sorted(seen.values(), key=lambda x: (x["road_m"] is None, x["road_m"], x["name"]))


# ---------------------------------------------------------------- recordings and the services

def audio_seconds(data: bytes) -> float | None:
    """Length of an Ogg/Opus voice note or a WAV file; None for anything else. Opus counts time in 48 kHz samples."""
    if data[:4] == b"OggS":
        last = data.rfind(b"OggS")
        if last + 14 <= len(data):
            granule = struct.unpack_from("<q", data, last + 6)[0]
            return granule / 48000.0 if granule > 0 else None
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE" and len(data) >= 44:
        rate = struct.unpack_from("<I", data, 28)[0]
        return (len(data) - 44) / rate if rate else None
    return None


def recordings(folder: Path = RECORDINGS) -> list[tuple[str, str, Path]]:
    """-> (recording key 'speaker/where/id', note id, file) for every audio file under the folder."""
    return sorted((p.relative_to(folder).with_suffix("").as_posix(), p.stem, p) for p in folder.rglob("*") if p.suffix.lower() in AUDIO) if folder.is_dir() else []


def sarvam(data: bytes, name: str, mode: str, key: str, timeout: float = 60.0) -> list[str]:
    """Sarvam's short-audio endpoint, with the language left for it to detect, as it will be for a rider's note."""
    import httpx
    r = httpx.post(SARVAM_URL, headers={"api-subscription-key": key}, files={"file": (name, data)},
                   data={"model": "saaras:v4", "language_code": "unknown", "mode": mode}, timeout=timeout)
    r.raise_for_status()
    t = (r.json().get("transcript") or "").strip()
    return [t] if t else []


def local(data: bytes, name: str, base_url: str, model: str, timeout: float = 120.0) -> list[str]:
    """A self-hosted model behind the transcription call many speech servers share (POST /v1/audio/transcriptions)."""
    import httpx
    r = httpx.post(f"{base_url.rstrip('/')}/v1/audio/transcriptions", files={"file": (name, data)}, data={"model": model}, timeout=timeout)
    r.raise_for_status()
    t = (r.json().get("text") or "").strip()
    return [t] if t else []


def transcribe(service: str, folder: Path, store: dict) -> int:
    """Send each recording the service has not heard yet. Returns how many were sent. A failure is kept as an error, not as silence."""
    done = 0
    if service == "sarvam":
        key = os.environ.get("SARVAM_API_KEY", "")
        if not key:
            raise SystemExit("set SARVAM_API_KEY to send recordings to Sarvam")
        calls = {f"sarvam:{m}": (lambda d, n, m=m: sarvam(d, n, m, key)) for m in SARVAM_MODES}
    else:
        base, model = os.environ.get("SPEECH_BASE_URL", ""), os.environ.get("SPEECH_MODEL", "default")
        if not base:
            raise SystemExit("set SPEECH_BASE_URL to the self-hosted speech server")
        calls = {f"local:{model}": (lambda d, n: local(d, n, base, model))}
    for key_, note_id, path in recordings(folder):
        data = path.read_bytes()
        for name, call in calls.items():
            if key_ in store.setdefault(name, {}):
                continue
            started = time.monotonic()
            try:
                entry = {"note": note_id, "texts": call(data, path.name)}
            except Exception as e:                # whatever the service did, record it and go on to the next recording
                entry = {"note": note_id, "texts": [], "error": str(e)[:200]}
            entry.update(wait_s=round(time.monotonic() - started, 2), seconds=audio_seconds(data))
            store[name][key_] = entry
            done += 1
    return done


def costs_of(store: dict) -> dict[str, dict]:
    out = {}
    for service, entries in store.items():
        waits = sorted(e["wait_s"] for e in entries.values() if e.get("wait_s") is not None)
        secs = [e["seconds"] for e in entries.values() if e.get("seconds")]
        rate = RS_PER_MINUTE.get(service.split(":")[0])
        out[service] = {"notes": len(entries), "wait_s": waits[len(waits) // 2] if waits else None,
                        "rs_per_note": (sum(secs) / len(secs) / 60.0 * rate) if secs and rate is not None else None}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--csv", type=Path, default=SHEET)
    ap.add_argument("--recordings", type=Path, default=RECORDINGS)
    ap.add_argument("--transcripts", type=Path, default=TRANSCRIPTS)
    ap.add_argument("--transcribe", choices=("sarvam", "local"), help="send recordings not yet heard to this service, then stop")
    ap.add_argument("--as-written", action="store_true", help="also score every sentence as if it had been heard perfectly")
    ap.add_argument("--out", type=Path, help="write the report here (Markdown)")
    ap.add_argument("--write-baseline", action="store_true", help=f"record the server's reading in {BASELINE.relative_to(ROOT)}")
    a = ap.parse_args()
    notes = load(a.csv)
    store = json.loads(a.transcripts.read_text(encoding="utf-8")) if a.transcripts.exists() else {}
    if a.transcribe:
        sent = transcribe(a.transcribe, a.recordings, store)
        tmp = a.transcripts.with_name(a.transcripts.name + ".tmp")
        tmp.write_text(json.dumps(store, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, a.transcripts)
        print(f"{sent} recordings sent to {a.transcribe}; what was heard is in {a.transcripts}")
        return 0
    heard_by: dict[str, dict[str, list[list[str]]]] = {}
    if a.as_written or a.write_baseline:
        heard_by[AS_WRITTEN] = {n.id: [[n.say]] for n in notes}
    for service, entries in store.items():
        for e in entries.values():
            heard_by.setdefault(service, {}).setdefault(e["note"], []).append(e["texts"])
    if not heard_by:
        raise SystemExit("nothing to score: no transcripts yet. Use --transcribe, or --as-written for the ceiling.")
    words, nots = page_words()
    sys.path.insert(0, str(ROOT / "api"))
    from app import gazetteer
    from app.db import close_pool, conn, open_pool          # the application's own pool: name normalisation reads through it
    open_pool()
    try:
        with conn() as c:
            by_service = {s: score(notes, h, words, nots, lambda t: gazetteer.suggest(c, t, limit=TOP)) for s, h in heard_by.items()}
            read = {s: understood(notes, h, lambda t: gazetteer.suggest(c, t)) for s, h in heard_by.items()}
            roads = road_distances(c, read[AS_WRITTEN]) if a.write_baseline else []
            c.rollback()
    finally:
        close_pool()
    when = date.today().isoformat()
    text = report(by_service, costs_of(store), when, read)
    if a.out:
        a.out.write_text(text, encoding="utf-8", newline="\n")
    if a.write_baseline:
        from app.channels.voice_note import NAMED_SNAP_M
        record = {"scored_on": when, "sheet": a.csv.name, "floors": {s: read_tally(r) for s, r in read.items()},
                  "named_snap_m": NAMED_SNAP_M, "road_m": roads}
        tmp = BASELINE.with_name(BASELINE.name + ".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, BASELINE)
    for s, results in read.items():
        x = read_tally(results)["all"]
        print(f"{s}, as the chat would read it: kind right {x['kind']} of {x['n']}; of {x['named']} named places, first {x['first']}, offered {x['offered']}; "
              f"of {x['rest']} other notes, ended right {x['rest_ok']}; wrong place shown {x['wrong']}")
    for s, results in by_service.items():
        x = tally(results)["all"]
        print(f"{s}: {x['n']} notes, kind right {x['kind']}; of {x['placed']} with a place, whole sentence {x['whole1']} first / {x['whole3']} in three, any phrase {x['phrase1']} / {x['phrase3']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
