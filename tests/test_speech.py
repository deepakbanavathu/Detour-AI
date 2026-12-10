"""Voice notes, the hearing side: fetching a recording into memory from each provider, its length, the speech service
behind a setting, and how the listening process starts. The network is a stand-in; nothing here calls anyone."""
import struct

import httpx
import pytest

from app.channels import speech, telegram, whatsapp

CAP = 4000
TOKEN = "wa-token-pytest"
BOT = "1234:bot-token-pytest"


def ogg(seconds: float, body: bytes = b"") -> bytes:
    """The smallest thing that reads as an Ogg/Opus recording of this length: one page whose position says so."""
    return b"OggS" + b"\x00\x04" + struct.pack("<q", int(seconds * 48000)) + b"\x00" * 13 + body


@pytest.fixture
def net(monkeypatch):
    """Every httpx.Client is answered by handler(request); the calls made are kept in order."""
    calls: list[httpx.Request] = []
    box = {"handler": None}

    def route(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return box["handler"](request, len(calls))

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(route), **kw))
    monkeypatch.setattr(whatsapp, "WHATSAPP_TOKEN", TOKEN)
    monkeypatch.setattr(whatsapp, "WHATSAPP_PHONE_ID", "555")
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", BOT)

    def use(handler):
        box["handler"] = handler
        calls.clear()
        return calls
    return use


# ---------------------------------------------------------------- WhatsApp: the id gives a link, the link gives the recording

LINK = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1908647269898587&ext=1765270300"


def test_whatsapp_fetch_is_two_steps_and_both_carry_the_token(net):
    note = ogg(7, b"x" * 100)

    def handler(request, n):
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.url.host == "graph.facebook.com":
            return httpx.Response(200, json={"url": LINK, "mime_type": "audio/ogg; codecs=opus", "file_size": len(note), "id": "1908647269898587"})
        return httpx.Response(200, content=note)

    calls = net(handler)
    assert whatsapp.fetch_media("1908647269898587", CAP) == (note, None)
    assert [str(c.url) for c in calls] == [f"https://graph.facebook.com/{whatsapp.WHATSAPP_API_VERSION}/1908647269898587", LINK]


def test_whatsapp_link_that_has_run_out_is_asked_for_again_once_and_no_more(net):
    note = ogg(5)

    def recovers(request, n):
        if request.url.host == "graph.facebook.com":
            return httpx.Response(200, json={"url": LINK, "file_size": len(note)})
        return httpx.Response(404) if n == 2 else httpx.Response(200, content=note)

    calls = net(recovers)
    assert whatsapp.fetch_media("m1", CAP) == (note, None) and len(calls) == 4

    def never(request, n):
        return httpx.Response(200, json={"url": LINK}) if request.url.host == "graph.facebook.com" else httpx.Response(404)

    calls = net(never)
    assert whatsapp.fetch_media("m1", CAP) == (None, "GONE") and len(calls) == 4


def test_whatsapp_recording_that_is_gone_too_big_or_slow(net):
    calls = net(lambda request, n: httpx.Response(404, json={"error": {"message": "Unsupported get request", "code": 100}}))
    assert whatsapp.fetch_media("m1", CAP) == (None, "GONE") and len(calls) == 1

    calls = net(lambda request, n: httpx.Response(200, json={"url": LINK, "file_size": CAP + 1}))
    assert whatsapp.fetch_media("m1", CAP) == (None, "TOO_BIG") and len(calls) == 1          # refused before the recording is asked for

    def no_size(request, n):                                     # Meta did not say how big: the download itself is cut off
        return httpx.Response(200, json={"url": LINK}) if n == 1 else httpx.Response(200, content=ogg(5, b"x" * (CAP * 3)))
    net(no_size)
    assert whatsapp.fetch_media("m1", CAP) == (None, "TOO_BIG")

    net(lambda request, n: httpx.Response(503))
    assert whatsapp.fetch_media("m1", CAP) == (None, "HTTP 503")

    def slow(request, n):
        raise httpx.ReadTimeout(f"timed out reading {request.url} with {TOKEN}", request=request)
    net(slow)
    data, why = whatsapp.fetch_media("m1", CAP)
    assert data is None and why == "ReadTimeout" and TOKEN not in why     # what went wrong is named; nothing that could hold the token is passed on


def test_fetch_without_credentials_calls_nobody(net, monkeypatch):
    calls = net(lambda request, n: httpx.Response(200))
    monkeypatch.setattr(whatsapp, "WHATSAPP_TOKEN", "")
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "")
    assert whatsapp.fetch_media("m1", CAP) == (None, "WhatsApp is not configured")
    assert telegram.fetch_file("f1", CAP) == (None, "Telegram is not configured")
    assert calls == []


# ---------------------------------------------------------------- Telegram: getFile gives a path, the path gives the recording

def test_telegram_fetch_asks_for_the_path_then_the_file(net):
    note = ogg(7)

    def handler(request, n):
        if request.url.path.endswith("/getFile"):
            assert request.url.params["file_id"] == "AwACAgUAAxkBAAIB"
            return httpx.Response(200, json={"ok": True, "result": {"file_id": "AwACAgUAAxkBAAIB", "file_size": len(note), "file_path": "voice/file_12.oga"}})
        return httpx.Response(200, content=note)

    calls = net(handler)
    assert telegram.fetch_file("AwACAgUAAxkBAAIB", CAP) == (note, None)
    assert [c.url.path for c in calls] == [f"/bot{BOT}/getFile", f"/file/bot{BOT}/voice/file_12.oga"]


def test_telegram_path_that_has_run_out_is_asked_for_again_once_and_the_rest(net):
    note = ogg(5)

    def recovers(request, n):
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/file_12.oga"}})
        return httpx.Response(404) if n == 2 else httpx.Response(200, content=note)

    calls = net(recovers)
    assert telegram.fetch_file("f1", CAP) == (note, None) and len(calls) == 4

    def never(request, n):
        return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/x.oga"}}) if request.url.path.endswith("/getFile") else httpx.Response(404)
    calls = net(never)
    assert telegram.fetch_file("f1", CAP) == (None, "GONE") and len(calls) == 4

    calls = net(lambda request, n: httpx.Response(400, json={"ok": False, "error_code": 400, "description": "Bad Request: invalid file_id"}))
    assert telegram.fetch_file("f1", CAP) == (None, "GONE") and len(calls) == 1

    calls = net(lambda request, n: httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/x.oga", "file_size": CAP + 1}}))
    assert telegram.fetch_file("f1", CAP) == (None, "TOO_BIG") and len(calls) == 1

    net(lambda request, n: httpx.Response(502, json={"ok": False, "description": "Bad Gateway"}))
    assert telegram.fetch_file("f1", CAP) == (None, "HTTP 502")

    def slow(request, n):
        raise httpx.ConnectTimeout(f"timed out connecting to {request.url}", request=request)
    net(slow)
    data, why = telegram.fetch_file("f1", CAP)
    assert data is None and why == "ConnectTimeout" and BOT not in why      # the address holds the bot token: it is never passed on


# ---------------------------------------------------------------- the recording in memory, and the service

def test_length_is_read_from_the_recording_itself():
    assert speech.ogg_seconds(ogg(7)) == 7.0 and speech.ogg_seconds(ogg(30.5, b"tail")) == 30.5
    two_pages = ogg(3) + ogg(12)                                    # the last page says where the recording ends
    assert speech.ogg_seconds(two_pages) == 12.0
    for not_a_note in (b"", b"OggS", b"ID3\x04\x00" + b"x" * 60, b"RIFF" + b"x" * 60, ogg(0)):
        assert speech.ogg_seconds(not_a_note) is None


def test_the_speech_service_is_chosen_by_a_setting_and_off_means_nobody_is_called(monkeypatch):
    monkeypatch.setattr(speech, "SPEECH_PROVIDER", "")
    assert not speech.configured() and speech.transcribe(ogg(5)) == (None, "speech is not configured")
    monkeypatch.setattr(speech, "SPEECH_PROVIDER", "log")
    assert speech.configured() and speech.transcribe(ogg(5)) == ([speech.LOG_HEARD], None)
    monkeypatch.setattr(speech, "SPEECH_PROVIDER", "a-service-not-written-yet")
    assert not speech.configured() and speech.transcribe(ogg(5))[0] is None


# ---------------------------------------------------------------- the listening process

def test_the_listening_process_does_not_start_public_on_default_secrets(monkeypatch):
    from app import config, voice_worker

    def opened():
        raise AssertionError("the database pool was opened before the secrets were checked")

    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://d.example.in")
    monkeypatch.setattr(config, "PII_KEY", "dev-only-key-change-me")
    monkeypatch.setattr(voice_worker, "open_pool", opened)
    with pytest.raises(RuntimeError, match="PII_KEY"):
        voice_worker.main()


def test_the_hearing_code_has_no_way_to_write_a_recording_down():
    from pathlib import Path

    import app.channels.speech as s
    import app.voice_worker as w
    for module in (s, w):
        src = Path(module.__file__).read_text(encoding="utf-8")
        for word in ("open(", "tempfile", "write_bytes", "write_text", "shutil", "pickle"):
            assert word not in src, f"{module.__name__} mentions {word}"
