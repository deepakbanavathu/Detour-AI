"""News RSS: advisories republished as clean text. Facts are extracted; article text is not kept beyond 7 days."""
from __future__ import annotations

import calendar
import ipaddress
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import feedparser
import httpx

from .text import html_to_text, relevant

UA = "DetourAI-ingest/0.4 (+https://github.com/deepakbanavathu/Detour-AI)"
MAX_REDIRECTS = 4


class Refused(httpx.HTTPError):
    """The address is not one a feed may send the poller to."""


def public_url(url: str) -> bool:
    """True for an http(s) address whose host resolves only to addresses on the public internet.

    A feed names the article links the poller fetches, and the poller runs beside the database and the host machine.
    Loopback, private, link-local (cloud metadata) and other reserved addresses are therefore never fetched."""
    try:
        u = urlsplit(url)
        host, port = u.hostname, u.port
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not host:
        return False
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, port or (443 if u.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return False

    def is_public(addr: str) -> bool:
        try:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            return False
        ip = getattr(ip, "ipv4_mapped", None) or ip            # ::ffff:127.0.0.1 is 127.0.0.1
        return ip.is_global

    return bool(found) and all(is_public(a) for a in found)


def _get(h: httpx.Client, url: str, headers: dict | None = None) -> httpx.Response:
    """GET that checks the address before every request, including each redirect it is sent on to."""
    # GUARD SEC-P0 S5: redirects are followed by hand so a public feed cannot bounce the poller to an internal address
    for _ in range(MAX_REDIRECTS + 1):
        if not public_url(url):
            raise Refused(f"refused: {urlsplit(url).hostname or url[:60]!r} did not resolve to a public http address")
        r = h.get(url, headers=headers)
        if not r.is_redirect or not r.headers.get("location"):
            return r
        url = urljoin(str(r.url), r.headers["location"])
    raise Refused("refused: too many redirects")


@dataclass
class Item:
    ext_id: str
    ts: datetime
    title: str
    text: str
    link: str


def parse_feed(content: bytes | str) -> list[Item]:
    d = feedparser.parse(content)
    items: list[Item] = []
    for e in d.entries:
        ext = e.get("id") or e.get("link") or e.get("title")
        if not ext:
            continue
        t = e.get("published_parsed") or e.get("updated_parsed")
        ts = datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc) if t else datetime.now(timezone.utc)
        body = ""
        if e.get("content"):
            body = " ".join(c.get("value", "") for c in e["content"])
        body = body or e.get("summary", "")
        items.append(Item(ext_id=str(ext)[:300], ts=ts, title=e.get("title", ""), text=html_to_text(body), link=e.get("link", "")))
    return items


def poll(url: str, etag: str | None, fetch_article: bool = True, timeout: float = 15.0) -> tuple[list[Item], str | None]:
    """Fetch the feed (conditional on etag), keep relevant items, optionally pull the article body for the sentences."""
    headers = {"User-Agent": UA}
    if etag:
        headers["If-None-Match"] = etag
    with httpx.Client(timeout=timeout, follow_redirects=False, headers={"User-Agent": UA}) as h:
        r = _get(h, url, headers)
        if r.status_code == 304:
            return [], etag
        r.raise_for_status()
        items = [i for i in parse_feed(r.content) if relevant(i.title + " " + i.text)]
        if fetch_article:
            for i in items[:8]:                       # politeness: at most 8 article fetches per poll
                if i.link and len(i.text) < 600:
                    try:
                        a = _get(h, i.link)
                        if a.status_code == 200:
                            i.text = html_to_text(a.text)[:20000]
                    except httpx.HTTPError:
                        pass
        return items, r.headers.get("etag") or etag
