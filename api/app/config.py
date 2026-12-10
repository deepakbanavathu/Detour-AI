import os

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://detour:detour@127.0.0.1:5432/akrid_detourai")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "change-me")
CITY_ID = int(os.environ.get("CITY_ID", "1"))

# Routing search window: bbox around origin/destination, expanded by this fraction of the
# straight-line distance and never less than MIN_PAD_DEG (about 2 km).
BBOX_PAD_FRACTION = 0.35
MIN_PAD_DEG = 0.02

# Weighting constants (blueprint Module 2.5)
ZONE_SOFT_MULT = 8.0
SUBMERGE_MULT = 4.0
UNKNOWN_GATE_COST_S = 120.0
FILTER_SPEED_CAP_KMH = 25.0
NARROW_TWO_WAY_MULT = 1.5      # time multiplier on two-way lanes too narrow to pass an oncoming vehicle of the same size (estimate)

# Optional LLM path for the IR stage: an OpenAI-compatible server (vLLM / llama.cpp) on the home box.
# Leave LLM_BASE_URL empty to run regex-only.
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "qwen2.5-7b-instruct-q4")
LLM_TIMEOUT_S = float(os.environ.get("LLM_TIMEOUT_S", "20"))

# Routing retries: widen the search window this many times when no path is found
ROUTE_BBOX_RETRIES = 2

# Commuter channel. Every value is optional: with none set, the channel code runs but sends nothing.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")      # e.g. https://d.example.in ; used for short links
PII_KEY = os.environ.get("PII_KEY", "dev-only-key-change-me")            # pgcrypto key for phone numbers and pins
PII_PEPPER = os.environ.get("PII_PEPPER", "dev-only-pepper-change-me")   # HMAC pepper for channel ids
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_ID = os.environ.get("WHATSAPP_PHONE_ID", "")
WHATSAPP_APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET", "")
WHATSAPP_VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
WHATSAPP_API_VERSION = os.environ.get("WHATSAPP_API_VERSION", "v25.0")
WHATSAPP_ALERT_TEMPLATE = os.environ.get("WHATSAPP_ALERT_TEMPLATE", "")      # approved utility template name
WHATSAPP_CLEARED_TEMPLATE = os.environ.get("WHATSAPP_CLEARED_TEMPLATE", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "")                            # '' = no fallback, 'log' = record only, 'msg91'
MSG91_AUTHKEY = os.environ.get("MSG91_AUTHKEY", "")
MSG91_TEMPLATE_ID = os.environ.get("MSG91_TEMPLATE_ID", "")
SMS_FALLBACK_AFTER_S = int(os.environ.get("SMS_FALLBACK_AFTER_S", "60"))
ALERTS_PER_DAY = int(os.environ.get("ALERTS_PER_DAY", "4"))                  # 2 per window, two windows

# CIFS feed (Waze for Cities format) and crowd reports
CIFS_MIN_CONFIDENCE = float(os.environ.get("CIFS_MIN_CONFIDENCE", "0.75"))   # only zones at least this sure are published
REPORTS_PER_DAY = int(os.environ.get("REPORTS_PER_DAY", "5"))
CHECK_AFTER_MIN = int(os.environ.get("CHECK_AFTER_MIN", "20"))               # "still blocked?" this long after an alert
# Spoken reports on the live route page. Off unless set to exactly 1: the phone's browser sends the rider's voice to
# its own speech service, so this is switched on deliberately, after it has been tried on real phones.
VOICE_REPORTS = os.environ.get("VOICE_REPORTS", "") == "1"
# Voice notes sent in the chat (WhatsApp, Telegram) as reports. Off unless set to exactly 1: a note goes on to a speech
# service, so this is switched on deliberately. With it off a voice note is ignored, as every message type we do not read is.
VOICE_NOTES = os.environ.get("VOICE_NOTES", "") == "1"
SPEECH_PROVIDER = os.environ.get("SPEECH_PROVIDER", "")                      # '' = nothing listens: notes are answered "cannot listen", none queued; 'log' = tests

# Route searches anyone can start (the pack, status and re-route addresses). Estimates, per server process: the live
# route page asks for status once a minute, so 30 a minute per route or trip leaves room for reloads.
PUBLIC_REQS_PER_MIN = int(os.environ.get("PUBLIC_REQS_PER_MIN", "30"))
PUBLIC_REROUTES_PER_MIN = int(os.environ.get("PUBLIC_REROUTES_PER_MIN", "10"))
PUBLIC_COMPUTE_MAX = int(os.environ.get("PUBLIC_COMPUTE_MAX", "8"))          # at once, of the pool's 20 connections

# Values published in this repository. Anyone can read them, so they protect nothing once the server is public.
DEFAULT_SECRETS = {
    "ADMIN_TOKEN": {"change-me", "change-me-admin", "local-admin", ""},
    "PII_KEY": {"dev-only-key-change-me", ""},
    "PII_PEPPER": {"dev-only-pepper-change-me", ""},
}


def default_secrets(values: dict | None = None) -> list[str]:
    """Names of the secrets still holding a published default (or nothing at all)."""
    v = values if values is not None else {"ADMIN_TOKEN": ADMIN_TOKEN, "PII_KEY": PII_KEY, "PII_PEPPER": PII_PEPPER}
    return [name for name, defaults in DEFAULT_SECRETS.items() if (v.get(name) or "") in defaults]


def check_secrets(public_base: str | None = None, values: dict | None = None) -> list[str]:
    """Called when the API or the worker starts. With a public address set, a default secret stops the start and the
    error names it; on a machine nobody else can reach, the names are returned so the caller can say so."""
    weak = default_secrets(values)
    if weak and (PUBLIC_BASE_URL if public_base is None else public_base):
        raise RuntimeError(f"PUBLIC_BASE_URL is set but {', '.join(weak)} still {'hold' if len(weak) > 1 else 'holds'} a default value. "
                           "Set real random values in .env (python -c \"import secrets;print(secrets.token_urlsafe(32))\") and start again.")
    return weak
