"""Operator endpoints: zone expiry and maintenance, feed sources, the review queue, usage."""
from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, HTTPException, Header, Query
from pydantic import BaseModel, Field

from .. import gazetteer, pipeline, usage, zones
from ..config import CITY_ID
from ..db import conn
from ..deps import _admin

router = APIRouter()


@router.post("/v1/admin/zones/expire")
def zones_expire(x_admin_token: Annotated[str | None, Header()] = None):
    """Run the 1.7 decay/expiry pass (cron this every 5 minutes)."""
    _admin(x_admin_token)
    with conn() as c:
        return zones.expire(c)


# ---------------------------------------------------------------- admin overlay

class EdgeStatePatch(BaseModel):
    edge_ids: list[int] = Field(min_length=1, max_length=5000)
    gate_state: str | None = Field(None, pattern="^(OPEN|CLOSED_REPORTED|CLOSED_INFERRED|UNKNOWN)$")
    two_wheeler_gap: bool | None = None
    zone_penalty: float | None = Field(None, ge=0, le=1, description="applied to both directions")
    profile_mask: int | None = Field(None, ge=0, le=127)
    speed_now_kmh: float | None = Field(None, ge=0, le=120)
    depth_est_m: float | None = Field(None, ge=0, le=3)


@router.post("/v1/admin/edges/state")
def admin_edge_state(body: EdgeStatePatch, x_admin_token: Annotated[str | None, Header()] = None):
    """Demo and field-override helper: set overlay state on edges directly (Module 5.2 does this autonomously)."""
    _admin(x_admin_token)
    sets: list[str] = []
    params: dict = {"ids": body.edge_ids}
    if body.gate_state is not None:
        sets.append("gate_state = %(gate_state)s")
        params["gate_state"] = body.gate_state
    if body.two_wheeler_gap is not None:
        sets.append("two_wheeler_gap = %(gap)s")
        params["gap"] = body.two_wheeler_gap
    if body.zone_penalty is not None:
        sets.append("zone_penalty_fwd = %(zp)s, zone_penalty_rev = %(zp)s, zone_mask = %(mask)s")
        params["zp"] = body.zone_penalty
        params["mask"] = body.profile_mask if body.profile_mask is not None else 127
    if body.speed_now_kmh is not None:
        sets.append("speed_now_kmh = %(spd)s")
        params["spd"] = body.speed_now_kmh
    if body.depth_est_m is not None:
        sets.append("depth_est_m = %(depth)s")
        params["depth"] = body.depth_est_m
    if not sets:
        raise HTTPException(400, "nothing to set")
    sets.append("updated_at = now()")
    with conn() as c:
        n = c.execute(f"UPDATE net.edge_dynamic SET {', '.join(sets)} WHERE edge_id = ANY(%(ids)s)", params).rowcount
        c.commit()
    return {"updated": n}


# ---------------------------------------------------------------- sources and review queue

class SourceIn(BaseModel):
    kind: str = Field(pattern="^(RSS|X)$")
    name: str = Field(min_length=2, max_length=80)
    handle: str = Field(min_length=2, max_length=300, description="feed URL for RSS, @handle for X")
    cred: float = Field(0.75, ge=0, le=1)
    interval_s: int = Field(300, ge=60, le=86400)
    fetch_article: bool = True


@router.get("/v1/sources")
def sources():
    with conn() as c:
        rows = c.execute(
            "SELECT source_id, kind, name, handle, cred, interval_s, enabled, last_polled, last_ok, last_error, items_total, zones_total "
            "FROM ingest.source WHERE city_id = %s ORDER BY kind, name", (CITY_ID,)).fetchall()
    for r in rows:
        r["state"] = source_state(r)
    return rows


def source_state(r: dict) -> str:
    """One word for the console: off, waiting for first poll, needs a key, failing, ok."""
    if not r["enabled"]:
        return "off"
    if r["last_polled"] is None:
        return "waiting for first poll"
    if (r["last_error"] or "").startswith("skipped"):
        return "needs a key"
    return "failing" if r["last_error"] else "ok"


@router.post("/v1/sources")
def source_add(body: SourceIn, x_admin_token: Annotated[str | None, Header()] = None):
    _admin(x_admin_token)
    if body.kind == "RSS" and not body.handle.startswith(("http://", "https://")):
        raise HTTPException(400, "an RSS source needs the feed URL")
    with conn() as c:
        row = c.execute(
            """
            INSERT INTO ingest.source (city_id, kind, name, handle, config, cred, interval_s)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)
            ON CONFLICT (city_id, kind, handle) DO UPDATE SET name = EXCLUDED.name, cred = EXCLUDED.cred,
              interval_s = EXCLUDED.interval_s, enabled = true
            RETURNING source_id
            """,
            (CITY_ID, body.kind, body.name, body.handle.strip(), json.dumps({"fetch_article": body.fetch_article}), body.cred, body.interval_s),
        ).fetchone()
        c.commit()
    return {"source_id": row["source_id"]}


@router.post("/v1/sources/{source_id}/enabled")
def source_enable(source_id: int, enabled: bool, x_admin_token: Annotated[str | None, Header()] = None):
    _admin(x_admin_token)
    with conn() as c:
        n = c.execute("UPDATE ingest.source SET enabled = %s WHERE source_id = %s AND city_id = %s", (enabled, source_id, CITY_ID)).rowcount
        c.commit()
    if not n:
        raise HTTPException(404, "source not found")
    return {"source_id": source_id, "enabled": enabled}


@router.post("/v1/sources/{source_id}/poll-now")
def source_poll_now(source_id: int, x_admin_token: Annotated[str | None, Header()] = None):
    """Make the worker check this source on its next tick (within 15 seconds)."""
    _admin(x_admin_token)
    with conn() as c:
        n = c.execute("UPDATE ingest.source SET last_polled = NULL WHERE source_id = %s AND city_id = %s AND enabled", (source_id, CITY_ID)).rowcount
        c.commit()
    if not n:
        raise HTTPException(404, "source not found or paused")
    return {"source_id": source_id, "queued": True}


@router.get("/v1/review")
def review_list(limit: int = Query(50, ge=1, le=200)):
    """Advisory sentences the pipeline could not place, newest first, with the closest gazetteer matches."""
    with conn() as c:
        return c.execute(
            """
            SELECT r.review_id, r.sentence, r.reason, r.anchor, r.candidates, r.created_at, m.source_type, m.source_handle
            FROM ingest.review r JOIN ingest.raw_message m USING (msg_id)
            WHERE r.status = 'OPEN' AND m.city_id = %s ORDER BY r.created_at DESC LIMIT %s
            """,
            (CITY_ID, limit),
        ).fetchall()


class ReviewIn(BaseModel):
    action: str = Field(pattern="^(alias|dismiss)$")
    gaz_id: int | None = None                     # for action=alias: the place the anchor text means


@router.post("/v1/review/{review_id}")
def review_resolve(review_id: int, body: ReviewIn, x_admin_token: Annotated[str | None, Header()] = None):
    """alias: teach the gazetteer that this anchor text means gaz_id, then re-run the sentence. dismiss: drop it."""
    _admin(x_admin_token)
    with conn() as c:
        r = c.execute(
            "SELECT r.*, m.source_cred, m.ts_published FROM ingest.review r JOIN ingest.raw_message m USING (msg_id) WHERE r.review_id = %s AND r.status = 'OPEN'",
            (review_id,)).fetchone()
        if r is None:
            raise HTTPException(404, "review item not found or already closed")
        if body.action == "dismiss":
            c.execute("UPDATE ingest.review SET status = 'DISMISSED', resolved_by = 'console' WHERE review_id = %s", (review_id,))
            c.commit()
            return {"review_id": review_id, "status": "DISMISSED"}
        if not body.gaz_id or not r["anchor"]:
            raise HTTPException(400, "alias needs gaz_id, and the item must have an anchor")
        c.execute("INSERT INTO geo.gazetteer_alias (alias, gaz_id, weight) VALUES (%s, %s, 1.0) ON CONFLICT (alias, gaz_id) DO UPDATE SET weight = 1.0",
                  (gazetteer.normalize(r["anchor"]), body.gaz_id))
        c.execute("UPDATE ingest.review SET status = 'RESOLVED', resolved_by = 'console' WHERE review_id = %s", (review_id,))
        c.commit()
        out = pipeline.process_sentence(c, r["msg_id"], r["sentence"], float(r["source_cred"]), r["ts_published"], commit=True)
    return {"review_id": review_id, "status": "RESOLVED", "rerun": {"ok": out.get("ok"), "zone": (out.get("zone") or {}).get("zone_id"), "reason": out.get("reason")}}


@router.get("/v1/usage")
def usage_summary(days: int = Query(7, ge=1, le=90)):
    """For the product owner: trips started and finished on the live route, switches, departures, and which app
    alert links were opened in."""
    with conn() as c:
        return usage.summary(c, days)
