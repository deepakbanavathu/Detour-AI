"""Text normalization (blueprint 1.3) and gazetteer resolution with disambiguation (1.5).

Deterministic by design: the same text and the same gazetteer give the same anchor.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .config import CITY_ID
from .db import conn

_URL = re.compile(r"https?://\S+|www\.\S+", re.I)
_MENTION = re.compile(r"(?<!\w)@\w+")
_HASH = re.compile(r"#(\w+)")
_NON_TEXT = re.compile(r"[^a-z0-9/\-\s.,;:()]+")
_WS = re.compile(r"\s+")

RESOLVE_MIN_SCORE = 0.62
RESOLVE_MIN_LEAD = 0.08

_abbrev: dict[int, list[tuple[re.Pattern, str]]] = {}


def _load_abbrev() -> None:
    with conn() as c:
        rows = c.execute("SELECT city_id, short, long FROM geo.abbreviation ORDER BY length(short) DESC").fetchall()
    _abbrev.clear()
    for r in rows:
        pat = re.compile(r"(?<![a-z0-9])" + re.escape(r["short"]) + r"(?![a-z0-9])")
        _abbrev.setdefault(int(r["city_id"]), []).append((pat, r["long"]))


def set_abbreviations(rows: list[tuple[int, str, str]]) -> None:
    """Load abbreviations from memory instead of the database: (city_id, short, long). Used by tests."""
    _abbrev.clear()
    for city_id, short, long in sorted(rows, key=lambda r: -len(r[1])):
        pat = re.compile(r"(?<![a-z0-9])" + re.escape(short) + r"(?![a-z0-9])")
        _abbrev.setdefault(int(city_id), []).append((pat, long))


def normalize(text: str, city_id: int = CITY_ID) -> str:
    """NFC, strip URLs/mentions/emoji, lowercase, expand abbreviations, collapse whitespace."""
    if not _abbrev:
        _load_abbrev()
    t = unicodedata.normalize("NFC", text)
    t = _URL.sub(" ", t)
    t = _MENTION.sub(" ", t)
    t = _HASH.sub(r"\1", t)
    t = t.lower()
    t = _NON_TEXT.sub(" ", t)
    for cid in (0, city_id):
        for pat, long in _abbrev.get(cid, []):
            t = pat.sub(long, t)
    return _WS.sub(" ", t).strip()


@dataclass
class Anchor:
    text: str
    gaz_id: int
    canonical: str
    feature_class: str
    geom_wkt: str          # EWKT in 4326
    score: float
    runner_up: float


class Unresolved(Exception):
    def __init__(self, text: str, candidates: list[dict]):
        super().__init__(f"could not resolve {text!r}")
        self.text = text
        self.candidates = candidates


_RESOLVE_SQL = """
SELECT g.gaz_id, g.canonical, g.feature_class, ST_AsEWKT(g.geom) AS geom_wkt,
       ST_Y(ST_Centroid(g.geom)) AS clat, ST_X(ST_Centroid(g.geom)) AS clng,
       0.55 * similarity(a.alias, %(q)s::text) * a.weight
     -- no reference point: neutral 0.5. (LEAST ignores NULLs, so COALESCE around it would score 0, not 0.5.)
     + 0.25 * CASE WHEN %(near)s::text IS NULL THEN 0.5
                   ELSE 1 - LEAST(ST_Distance(g.geom::geography, ST_GeomFromEWKT(%(near)s::text)::geography), 15000) / 15000 END
     -- popularity is the map's importance since migration 023 (0 to about 7): a well-known place leads a small one of the
     -- same name. Measured on the answer sheet: 6 names that went to review now resolve to the right place, none to a wrong one.
     + 0.10 * LEAST(g.popularity / 8, 1)
     + 0.10 * (g.beat_zone IS NOT DISTINCT FROM %(beat)s::text AND %(beat)s::text IS NOT NULL)::int AS score
FROM geo.gazetteer_alias a JOIN geo.gazetteer g USING (gaz_id)
WHERE g.city_id = %(city)s::smallint AND a.alias %% %(q)s::text
  AND (%(within)s::text IS NULL OR ST_DWithin(g.geom::geography, ST_GeomFromEWKT(%(within)s::text)::geography, 1200))
ORDER BY score DESC
LIMIT 8
"""

# More specific classes win when one place is stored twice (a named underpass is also a named road).
_CLASS_RANK = {"UNDERPASS": 0, "FLYOVER": 0, "BRIDGE": 0, "JUNCTION": 1, "SIGNAL": 1, "GATE": 1, "LANDMARK": 2, "AREA": 3, "ROAD": 4}
SAME_PLACE_M = 300.0


def _collapse(rows: list[dict]) -> list[dict]:
    """Merge candidates that are the same name at the same place, keeping the best score and the most specific class."""
    import math
    out: list[dict] = []
    for r in rows:
        twin = next((o for o in out if o["canonical"].lower() == r["canonical"].lower() and
                     math.hypot((o["clat"] - r["clat"]) * 110540, (o["clng"] - r["clng"]) * 111320 * math.cos(math.radians(r["clat"]))) <= SAME_PLACE_M), None)
        if twin is None:
            out.append(dict(r))
        elif _CLASS_RANK.get(r["feature_class"], 5) < _CLASS_RANK.get(twin["feature_class"], 5):
            # GUARD PLACE-SUGGEST: suggestion rows carry no geom_wkt; copy what the row has, or a name stored twice answers 500
            twin.update({k: r[k] for k in ("gaz_id", "feature_class", "geom_wkt", "clat", "clng") if k in r})
            twin["score"] = max(float(twin["score"]), float(r["score"]))
    return out


def resolve(c, text: str, city_id: int = CITY_ID, near_wkt: str | None = None,
            beat: str | None = None, within_wkt: str | None = None) -> Anchor:
    """Resolve an anchor string to one gazetteer feature or raise Unresolved with the candidates."""
    q = normalize(text, city_id)
    rows = _collapse(c.execute(_RESOLVE_SQL, {"q": q, "near": near_wkt, "beat": beat, "city": city_id, "within": within_wkt}).fetchall())
    if not rows:
        raise Unresolved(text, [])
    top = rows[0]
    runner = float(rows[1]["score"]) if len(rows) > 1 else 0.0
    if float(top["score"]) < RESOLVE_MIN_SCORE or float(top["score"]) - runner < RESOLVE_MIN_LEAD:
        raise Unresolved(text, [dict(r) for r in rows[:3]])
    return Anchor(text=text, gaz_id=int(top["gaz_id"]), canonical=top["canonical"], feature_class=top["feature_class"],
                  geom_wkt=top["geom_wkt"], score=float(top["score"]), runner_up=runner)


def candidates(c, text: str, city_id: int = CITY_ID, limit: int = 5) -> list[dict]:
    q = normalize(text, city_id)
    rows = _collapse(c.execute(_RESOLVE_SQL, {"q": q, "near": None, "beat": None, "city": city_id, "within": None}).fetchall())
    return rows[:limit]


# ---------------------------------------------------------------- suggestions while typing

_SUGGEST_SQL = """
SELECT g.gaz_id, g.canonical, g.feature_class,
       ST_Y(ST_Centroid(g.geom)) AS clat, ST_X(ST_Centroid(g.geom)) AS clng,
       -- the whole name first, when it is the place's own name or its name in another script (weight 0.95 and up):
       -- a shortened form the index makes, such as a road's name without "main road", does not count as the whole name
       min(CASE WHEN a.alias = %(q)s::text AND a.weight >= 0.95 THEN 0 WHEN a.alias LIKE %(prefix)s THEN 1 WHEN a.alias LIKE %(word)s THEN 2
                WHEN a.alias LIKE %(inside)s THEN 3 ELSE 4 END) AS rank,
       max(similarity(a.alias, %(q)s::text)) AS score
FROM geo.gazetteer_alias a JOIN geo.gazetteer g USING (gaz_id)
WHERE g.city_id = %(city)s::smallint AND (a.alias LIKE %(inside)s OR a.alias %% %(q)s::text)
GROUP BY g.gaz_id
ORDER BY rank,
         CASE g.feature_class WHEN 'AREA' THEN 0 WHEN 'JUNCTION' THEN 1 WHEN 'LANDMARK' THEN 1 WHEN 'FLYOVER' THEN 1 WHEN 'UNDERPASS' THEN 1 ELSE 2 END,
         g.popularity DESC, length(g.canonical), score DESC
LIMIT 24
"""


def like_escape(q: str) -> str:
    """Typed text as a literal inside a LIKE pattern."""
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_JOINERS = str.maketrans("", "", "‌‍")
_NOT_SEARCH = re.compile(r"[^a-z0-9/\- ؀-ۿݐ-ݿऀ-෿]+")


def search_text(text: str, city_id: int = CITY_ID) -> str:
    """What was typed, as the place index stores names (geo.norm_alias, migration 023).

    Latin text is cleaned as normalize() cleans it, then loses the . , ; : ( ) that normalize() keeps for reading posts and
    that no stored name has ("Dr. Amb" must find "Dr. Ambedkar Road"). Text in Telugu, Hindi, Urdu or a neighbouring script
    keeps its letters and vowel signs and loses only the invisible joiners, which people type or leave out for the same word."""
    if text.isascii():
        # GUARD SEARCH-BETTER: names are matched by their start; one full stop kept here hid 500 names such as "Dr. ..."
        return _WS.sub(" ", _NOT_SEARCH.sub(" ", normalize(text, city_id))).strip()
    if not _abbrev:
        _load_abbrev()
    # GUARD SEARCH-BETTER: normalize() deletes every non-Latin letter; a name typed in Telugu must reach the index whole
    t = _NOT_SEARCH.sub(" ", unicodedata.normalize("NFC", text).translate(_JOINERS).lower())
    for cid in (0, city_id):
        for pat, long in _abbrev.get(cid, []):
            t = pat.sub(long, t)
    return _WS.sub(" ", t).strip()


def suggest(c, text: str, city_id: int = CITY_ID, limit: int = 8) -> list[dict]:
    """Places for a half-typed name. resolve() wants a whole name (trigram similarity of 0.45 or more), which a few
    typed letters never reach; this matches the start of a name first, then the start of any word, then anywhere."""
    q = search_text(text, city_id)
    if len(q) < 2:
        return []
    e = like_escape(q)
    rows = c.execute(_SUGGEST_SQL, {"q": q, "city": city_id, "prefix": e + "%", "word": "% " + e + "%", "inside": "%" + e + "%"}).fetchall()
    return _collapse(rows)[:limit]
