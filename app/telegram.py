"""Handle updates Telegram sends to the webhook."""
import logging
from datetime import datetime, timedelta
from typing import Optional, Tuple

import httpx

from . import config, db
from .leave import parse_leave
from .parser import parse

log = logging.getLogger("attendance.telegram")

UNDERSTOOD = "👍"
NOT_SURE = "🤔"


def handle_update(update: dict) -> Optional[Tuple[int, int, str]]:
    """Record what a group message says. Returns (chat_id, message_id, emoji) to react with, if any."""
    edited = "edited_message" in update
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return None
    sender = msg.get("from") or {}
    chat = msg.get("chat") or {}
    if not sender or sender.get("is_bot") or chat.get("type") == "private":
        return None
    chat_id = chat["id"]
    if config.ALLOWED_CHAT_IDS and chat_id not in config.ALLOWED_CHAT_IDS:
        log.info("Ignoring message from chat %s (%s), not in ALLOWED_CHAT_IDS", chat_id, chat.get("title"))
        return None

    text = msg.get("text") or msg.get("caption") or ""
    sent = datetime.fromtimestamp(msg["date"], config.TZ)  # for edits this is still the original send time
    message_id = msg["message_id"]
    name = " ".join(p for p in (sender.get("first_name"), sender.get("last_name")) if p) or str(sender["id"])

    # 1. Check-in / check-out
    parsed = parse(text, sent)
    if parsed is not None:
        db.save_event(
            chat_id=chat_id,
            message_id=message_id,
            user_id=sender["id"],
            name=name,
            username=sender.get("username"),
            kind=parsed.kind,
            sent=sent,
            happened=parsed.event_time,
            reported=parsed.reported,
            text=text,
        )
        if edited:
            db.replace_message_leaves(chat_id, message_id, [])
        log.info("Logged %s for %s at %s (chat %s)", parsed.kind, name, parsed.event_time, chat_id)
        return None
    if edited:  # edited into something that is no longer a check-in/out
        db.delete_event(chat_id, message_id)

    # 2. Leave ("ሴና ፍቃድ", "ዲሪባ ግማሽ ቀን ፍቃድ", ...)
    req = parse_leave(text)
    if req is None:
        if edited:
            db.replace_message_leaves(chat_id, message_id, [])
        return None

    if req.names:
        people = db.name_index().resolve(req.names)
    else:  # "ከሰዓት እረፍት" with no name: the sender means themselves
        db.ensure_member(sender["id"], name, sender.get("username"))
        people = [(sender["id"], name)]
    start = (sent + timedelta(days=req.start_offset)).date()
    db.replace_message_leaves(
        chat_id,
        message_id,
        [
            dict(user_id=uid, name_text=written, kind=req.kind, start=start, days=req.days, part=req.part,
                 source="telegram", text=text, posted_by=sender["id"])
            for uid, written in people
        ],
    )
    known = bool(people) and all(uid for uid, _ in people)
    log.info("Leave %s %.1f day(s) from %s for %s (posted by %s)", req.kind, req.days, start, people, name)
    return chat_id, message_id, UNDERSTOOD if known else NOT_SURE


async def react(chat_id: int, message_id: int, emoji: str) -> None:
    """Put an emoji reaction on a message, so the poster sees the bot understood it."""
    if not config.BOT_TOKEN or not config.PUBLIC_URL:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(
                f"https://api.telegram.org/bot{config.BOT_TOKEN}/setMessageReaction",
                json={"chat_id": chat_id, "message_id": message_id, "reaction": [{"type": "emoji", "emoji": emoji}]},
            )
        if not r.json().get("ok"):
            log.info("Reaction not set: %s", r.text[:200])
    except Exception:  # a missing reaction is never worth failing over
        log.exception("Could not react to message")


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
