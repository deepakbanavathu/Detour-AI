"""A voice note's recording, held in memory only: fetching it under a size limit, its length, and the speech service.

The service that turns a recording into words is pluggable, like SMS: SPEECH_PROVIDER='' means nothing listens;
'log' calls nobody and answers with one fixed sentence (tests, and trying the loop end to end without a service).
The real service is added here once it has been chosen from measurements on our own recordings
(scripts/voice_note_score.py). Nothing in this module keeps a recording: it is bytes passed in and words passed out.
"""
from __future__ import annotations

import struct

import httpx

from ..config import SPEECH_PROVIDER

MAX_NOTE_BYTES = 1_000_000      # estimate: a 30 s Opus voice note is 60 to 250 kB; this stops a long file before it is all read
LOG_HEARD = "water logging near Charminar"


def configured() -> bool:
    return SPEECH_PROVIDER == "log"


def download(cl: httpx.Client, url: str, headers: dict, max_bytes: int) -> tuple[bytes | None, str | None]:
    """A file into memory, cut off once it passes max_bytes.
    -> (bytes, None), or (None, why): EXPIRED when the link no longer works, TOO_BIG, or 'HTTP <status>'."""
    with cl.stream("GET", url, headers=headers) as r:
        if r.status_code in (401, 403, 404, 410):
            return None, "EXPIRED"
        if r.status_code != 200:
            return None, f"HTTP {r.status_code}"
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > max_bytes:
                return None, "TOO_BIG"
        return bytes(buf), None


def ogg_seconds(data: bytes) -> float | None:
    """Length of an Ogg/Opus recording, which is what both WhatsApp and Telegram send for a voice note; None for
    anything else. The last page carries where the recording ends, counted in 48 kHz samples."""
    if data[:4] != b"OggS":
        return None
    last = data.rfind(b"OggS")
    if last + 14 > len(data):
        return None
    granule = struct.unpack_from("<q", data, last + 6)[0]
    return granule / 48000.0 if granule > 0 else None


def transcribe(data: bytes, timeout: float = 20.0) -> tuple[list[str] | None, str | None]:
    """A recording -> (what was heard, best guess first; None) or (None, why not). `timeout` is for the real service."""
    if SPEECH_PROVIDER == "log":
        return [LOG_HEARD], None
    return None, "speech is not configured"
