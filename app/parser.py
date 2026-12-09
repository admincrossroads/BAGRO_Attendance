"""Turn a group message like "መውጫ 4:45" into an attendance event."""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from . import config

TIME_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[:.]\s*(\d{2})(?!\d)")

# A written time must be within this distance of when the message was sent.
MAX_BACKDATE = timedelta(hours=6)
MAX_FUTURE = timedelta(minutes=30)


@dataclass
class Parsed:
    kind: str  # "in" or "out"
    event_time: datetime  # when it actually happened (local time)
    reported: bool  # True if the member wrote the time in the message


def classify(text: str) -> Optional[str]:
    """Return "in", "out" or None for an unrelated message."""
    t = text.strip()
    has_in = any(w in t for w in config.CHECKIN_WORDS)
    has_out = any(w in t for w in config.CHECKOUT_WORDS)
    if has_in == has_out:  # neither, or both (ambiguous)
        return None
    # Ignore long chat messages that happen to contain the word.
    if len(t) > 40:
        return None
    return "in" if has_in else "out"


def resolve_written_time(hour: int, minute: int, sent: datetime) -> Optional[datetime]:
    """Pick the real clock time a member meant by "h:mm".

    "4:45" could be 4:45 AM, 4:45 PM, or Ethiopian clock (4:45 = 10:45).
    We try every reading on the sent day and the day before and keep the one
    closest to the moment the message was sent.
    """
    if minute > 59 or hour > 23:
        return None
    hours = {hour % 24}
    if hour <= 12:
        h12 = hour % 12
        hours |= {h12, h12 + 12, (h12 + 6) % 24, (h12 + 18) % 24}  # 12h and Ethiopian readings
    best = None
    for day_offset in (0, -1):
        base = (sent + timedelta(days=day_offset)).replace(second=0, microsecond=0)
        for h in hours:
            cand = base.replace(hour=h, minute=minute)
            diff = sent - cand
            if -MAX_FUTURE <= diff <= MAX_BACKDATE:
                if best is None or abs(diff) < abs(sent - best):
                    best = cand
    return best


def parse(text: str, sent: datetime) -> Optional[Parsed]:
    """`sent` must be a timezone-aware datetime in local time."""
    if not text:
        return None
    kind = classify(text)
    if kind is None:
        return None
    m = TIME_RE.search(text)
    if m:
        written = resolve_written_time(int(m.group(1)), int(m.group(2)), sent)
        if written is not None:
            return Parsed(kind, written, True)
    return Parsed(kind, sent, False)
