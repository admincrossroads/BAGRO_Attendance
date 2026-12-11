"""Settings, read from environment variables (or a local .env file)."""
import hashlib
import os
from datetime import time, timedelta, timezone

try:  # optional, for local development
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _time(value: str) -> time:
    h, m = value.strip().split(":")
    return time(int(h), int(m))


# Ethiopia is UTC+3 all year (no daylight saving).
TZ = timezone(timedelta(hours=3), "EAT")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# Public URL of this service. Render sets RENDER_EXTERNAL_URL automatically.
PUBLIC_URL = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")

# Secret Telegram sends with every webhook call, so nobody else can post fake check-ins.
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET") or (
    hashlib.sha256(("webhook:" + BOT_TOKEN).encode()).hexdigest()[:40] if BOT_TOKEN else ""
)

# Postgres URL in production; a local SQLite file otherwise.
# On Neon, DATABASE_URL is the pooled (-pooler) URL used for normal queries, and
# DATABASE_URL_UNPOOLED is the direct URL, used only to create the tables.
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///attendance.db")
DATABASE_URL_UNPOOLED = os.getenv("DATABASE_URL_UNPOOLED", "")

# Only accept messages from these chat ids (comma separated). Empty = any group the bot is in.
ALLOWED_CHAT_IDS = {
    int(x) for x in os.getenv("ALLOWED_CHAT_IDS", "").replace(" ", "").split(",") if x
}

DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
# Optional: key for signing login cookies. If unset it's derived from the password and bot token.
SESSION_SECRET = os.getenv("SESSION_SECRET", "")

# Should people who post in the group but aren't on the staff list show on the dashboard
# straight away? Off by default: you choose who to follow on the Members page.
FOLLOW_NEW_MEMBERS = os.getenv("FOLLOW_NEW_MEMBERS", "0").lower() in ("1", "true", "yes")

# Working day rules.
WORK_START = _time(os.getenv("WORK_START", "08:30"))
LATE_GRACE_MINUTES = int(os.getenv("LATE_GRACE_MINUTES", "0"))
# A check-out inside this window (followed by a check-in) is counted as lunch.
LUNCH_WINDOW_START = _time(os.getenv("LUNCH_WINDOW_START", "11:00"))
LUNCH_WINDOW_END = _time(os.getenv("LUNCH_WINDOW_END", "14:30"))

# Words that mean check-in / check-out. Extra spellings can be added via env vars.
# Misspellings seen in the group's history: መገቢያ, መግበያ (and መመግበያ, which contains it), መወጫ.
CHECKIN_WORDS = ["መግቢያ", "መግብያ", "መግቢአ", "መገቢያ", "መግበያ"] + [
    w for w in os.getenv("EXTRA_CHECKIN_WORDS", "").split(",") if w.strip()
]
CHECKOUT_WORDS = ["መውጫ", "መዉጫ", "መወጫ", "መውጪ"] + [
    w for w in os.getenv("EXTRA_CHECKOUT_WORDS", "").split(",") if w.strip()
]
