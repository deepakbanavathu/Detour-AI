"""Score place search against an answer sheet.

The sheet (tests/data/search_queries.csv) lists things a person might type, each with the place it should find:
query, expected, lat, lng, within_m, group, source. A query is a hit when one of the first eight suggestions from the
city's own place index lies within `within_m` metres of the expected point; the rank of the first such suggestion is
kept, so the score says how often the right place is first, in the first three, or on the list at all.

Only the city's own index is asked (gazetteer.suggest). The outside geocoder the console falls back to is not: it is a
third party's service, its answers change, and it must not be called a hundred times by a test.

usage, beside a database with a place index:
  DATABASE_URL=postgresql://detour:...@127.0.0.1:5432/akrid_detourai python scripts/search_score.py
  ... --out docs/SEARCH_SCORE.md            write the report
  ... --write-baseline                      record this run as the floor the database test holds search to
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHEET = ROOT / "tests" / "data" / "search_queries.csv"
BASELINE = ROOT / "tests" / "data" / "search_baseline.json"
TOP = 8                                   # how many suggestions a person is shown
CUTS = (1, 3, 8)


@dataclass(frozen=True)
class Query:
    query: str
    expected: str
    lat: float
    lng: float
    within_m: float
    group: str
    source: str                           # osm-index: the index's own area centre; memory: typed in from memory, confirmed by a person 2026-12-08


def load(path: Path = SHEET) -> list[Query]:
    with open(path, encoding="utf-8", newline="") as f:
        rows = [Query(r["query"], r["expected"], float(r["lat"]), float(r["lng"]), float(r["within_m"]), r["group"], r["source"])
                for r in csv.DictReader(f)]
    seen: set[str] = set()
    for r in rows:
        if not r.query.strip() or r.query in seen:
            raise ValueError(f"the sheet has an empty or repeated query: {r.query!r}")
        if not (-90 <= r.lat <= 90 and -180 <= r.lng <= 180) or r.within_m <= 0:
            raise ValueError(f"the sheet has a bad point or distance for {r.query!r}")
        seen.add(r.query)
    return rows


def metres(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distance over the ground, good to well under one percent at city scale."""
    return math.hypot((lat2 - lat1) * 110540.0, (lng2 - lng1) * 111320.0 * math.cos(math.radians((lat1 + lat2) / 2)))


def rank_of(q: Query, suggestions: list[dict]) -> int | None:
    """1 for the first suggestion, 2 for the second ...: the first one that is the expected place. None when none is."""
    for i, s in enumerate(suggestions[:TOP], 1):
        if metres(q.lat, q.lng, float(s["clat"]), float(s["clng"])) <= q.within_m:
            return i
    return None


def tally(results: list[tuple[Query, int | None]]) -> dict[str, dict[str, int]]:
    """Per group and for the whole sheet: how many queries, and how many found within the first 1, 3 and 8."""
    out: dict[str, dict[str, int]] = {}
    for q, rank in results:
        for key in (q.group, "all"):
            t = out.setdefault(key, {"n": 0, **{f"top{c}": 0 for c in CUTS}})
            t["n"] += 1
            for c in CUTS:
                t[f"top{c}"] += int(rank is not None and rank <= c)
    return out


def below(now: dict[str, dict[str, int]], floor: dict[str, dict[str, int]]) -> list[str]:
    """Where this run finds fewer than the recorded floor did. Empty when search is at least as good everywhere."""
    out = []
    for group, was in floor.items():
        got = now.get(group)
        if got is None:
            out.append(f"{group}: the group is no longer in the sheet")
            continue
        out += [f"{group}: top {c} was {was[f'top{c}']} of {was['n']}, now {got[f'top{c}']} of {got['n']}"
                for c in CUTS if got[f"top{c}"] < was[f"top{c}"]]
    return out


def run(c, queries: list[Query]) -> list[tuple[Query, int | None, list[dict]]]:
    sys.path.insert(0, str(ROOT / "api"))
    from app import gazetteer
    out = []
    for q in queries:
        found = gazetteer.suggest(c, q.query, limit=TOP)
        out.append((q, rank_of(q, found), found))
    return out


def report(results: list[tuple[Query, int | None, list[dict]]], when: str) -> str:
    t = tally([(q, r) for q, r, _ in results])
    order = [g for g in dict.fromkeys(q.group for q, _, _ in results)] + ["all"]
    lines = ["# Place search score", "",
             f"Scored on {when} against `tests/data/search_queries.csv` by `scripts/search_score.py`.",
             "A query counts as found when a suggestion from the city's own place index lies within the sheet's distance of the expected point.",
             "The outside geocoder the console falls back to is not asked.", "",
             "| Kind of query | Queries | First suggestion | In the first three | In the first eight |", "| --- | --- | --- | --- | --- |"]
    for g in order:
        x = t[g]
        lines.append(f"| {'All' if g == 'all' else g.capitalize()} | {x['n']} | {x['top1']} | {x['top3']} | {x['top8']} |")
    missed = [(q, f) for q, r, f in results if r is None]
    lines += ["", f"## Not found ({len(missed)})", "", "| Typed | Should find | What came first instead | Expected point from |", "| --- | --- | --- | --- |"]
    for q, f in missed:
        first = f"{f[0]['canonical']} ({f[0]['feature_class'].lower()})" if f else "nothing"
        lines.append(f"| {q.query} | {q.expected} | {first} | {q.source} |")
    late = [(q, r, f) for q, r, f in results if r is not None and r > 1]
    lines += ["", f"## Found, but not first ({len(late)})", "", "| Typed | Should find | Position | What came first |", "| --- | --- | --- | --- |"]
    for q, r, f in late:
        lines.append(f"| {q.query} | {q.expected} | {r} | {f[0]['canonical']} ({f[0]['feature_class'].lower()}) |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--csv", type=Path, default=SHEET)
    ap.add_argument("--out", type=Path, help="write the report here (Markdown)")
    ap.add_argument("--write-baseline", action="store_true", help=f"record this run in {BASELINE.relative_to(ROOT)}")
    a = ap.parse_args()
    sys.path.insert(0, str(ROOT / "api"))
    from app.db import close_pool, conn, open_pool          # the application's own pool: name normalisation reads through it
    queries = load(a.csv)
    open_pool()
    try:
        with conn() as c:
            results = run(c, queries)
            c.rollback()
    finally:
        close_pool()
    when = date.today().isoformat()
    t = tally([(q, r) for q, r, _ in results])
    text = report(results, when)
    if a.out:
        a.out.write_text(text, encoding="utf-8", newline="\n")
    if a.write_baseline:
        BASELINE.write_text(json.dumps({"scored_on": when, "sheet": a.csv.name, "found": t}, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    x = t["all"]
    print(f"{x['n']} queries: first {x['top1']}, first three {x['top3']}, first eight {x['top8']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
