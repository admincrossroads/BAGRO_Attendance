"""Handle updates Telegram sends to the webhook."""
import logging
from datetime import datetime

import httpx

from . import config, db
from .parser import parse

log = logging.getLogger("attendance.telegram")


def handle_update(update: dict) -> None:
    edited = "edited_message" in update
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return
    sender = msg.get("from") or {}
    chat = msg.get("chat") or {}
    if not sender or sender.get("is_bot") or chat.get("type") == "private":
        return
    chat_id = chat["id"]
    if config.ALLOWED_CHAT_IDS and chat_id not in config.ALLOWED_CHAT_IDS:
        log.info("Ignoring message from chat %s (%s), not in ALLOWED_CHAT_IDS", chat_id, chat.get("title"))
        return

    text = msg.get("text") or msg.get("caption") or ""
    sent = datetime.fromtimestamp(msg["date"], config.TZ)  # for edits this is still the original send time
    parsed = parse(text, sent)
    if parsed is None:
        if edited:  # edited into something that is no longer a check-in/out
            db.delete_event(chat_id, msg["message_id"])
        return

    name = " ".join(p for p in (sender.get("first_name"), sender.get("last_name")) if p) or str(sender["id"])
    db.save_event(
        chat_id=chat_id,
        message_id=msg["message_id"],
        user_id=sender["id"],
        name=name,
        username=sender.get("username"),
        kind=parsed.kind,
        sent=sent,
        happened=parsed.event_time,
        reported=parsed.reported,
        text=text,
    )
    log.info("Logged %s for %s at %s (chat %s)", parsed.kind, name, parsed.event_time, chat_id)


async def register_webhook() -> None:
    """Point Telegram at this service. Safe to call on every start."""
    if not (config.BOT_TOKEN and config.PUBLIC_URL):
        log.warning("BOT_TOKEN or PUBLIC_URL missing: webhook not registered")
        return
    url = f"{config.PUBLIC_URL}/telegram/webhook"
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(
            f"https://api.telegram.org/bot{config.BOT_TOKEN}/setWebhook",
            json={
                "url": url,
                "secret_token": config.WEBHOOK_SECRET,
                "allowed_updates": ["message", "edited_message"],
            },
        )
    log.info("setWebhook -> %s: %s", url, r.json())
