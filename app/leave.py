"""Read leave messages like "ሴና ፍቃድ", "ዲሪባ:-ግማሽ ቀን ፍቃድ" or "በላይነሽ:- 3 ቀን ፍቃድ".

Leave is posted by a colleague or manager and names the person on leave by a
nickname, so the result is a list of names to look up, plus the kind and length.
"""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

KINDS = {
    "leave": "On leave",
    "rest": "Sick / rest",
    "outside": "Working outside",
}

# Order matters: the first kind whose word appears wins.
KIND_WORDS = [
    ("rest", ["እረፍት", "ዕረፍት", "ረፍት", "ህክምና", "ሕክምና", "checkup", "check up", "check-up", "sick"]),
    ("leave", ["ፍቃድ", "ፈቃድ", "ፍቃደ", "ፈቃደ", "leave"]),
    ("outside", ["ውጪ", "ዉጪ", "ውጭ", "ፊልድ", "field"]),
]

AMHARIC_NUMBERS = {"አንድ": 1, "ሁለት": 2, "ሶስት": 3, "ሦስት": 3, "አራት": 4, "አምስት": 5, "ስድስት": 6, "ሰባት": 7}

# Words that describe the leave, not the person. Removed before looking for names.
FILLER = {
    "ግማሽ", "ቀን", "ቀናት", "ከሰዓት", "ከሰአት", "ከሰዐት", "ከሠዓት", "ጠዋት", "ጧት", "ተጨማሪ", "ተቸማሪ", "ዛሬ", "ነገ",
    "እና", "ብቻ", "ላይ", "ነው", "ናት", "ነች", "ነበር", "የህክምና", "የሕክምና", "ለ", "ጋሽ", "አቶ", "ወ/ሮ", "ወሮ", "ወ/ት",
    "half", "day", "days", "today", "tomorrow", "and", "is", "on", "the", "for", "afternoon", "morning", "up", "check",
}
WEEKDAYS = ["ሰኞ", "ማክሰኞ", "ረቡዕ", "ረቡእ", "እሮብ", "ሮብ", "ሐሙስ", "ሀሙስ", "ሃሙስ", "አርብ", "ዓርብ", "ቅዳሜ", "እሁድ", "እሑድ"]
FILLER |= set(WEEKDAYS) | {"ከ" + w for w in WEEKDAYS} | {"እስከ" + w for w in WEEKDAYS}

SEPARATORS = re.compile(r"[\s:;,/\\|.\-–—_፣።፤፥!?()\[\]\"'“”‘’]+")
DIGITS = re.compile(r"\d+")


@dataclass
class LeaveRequest:
    kind: str  # leave / rest / outside
    days: float  # 0.5, 1, 2, 3 ...
    part: Optional[str]  # "am" / "pm" for a half day, else None
    start_offset: int  # 0 = the day it was posted, 1 = tomorrow
    names: List[str] = field(default_factory=list)  # nicknames as written


def normalize(name: str) -> str:
    """Fold Amharic letters that sound the same (ሐ/ኀ→ሀ, ሠ→ሰ, ዐ→አ, ጸ→ፀ, ዉ→ው) and lowercase Latin."""
    out = []
    for ch in name.strip():
        cp = ord(ch)
        for src, dst in ((0x1210, 0x1200), (0x1280, 0x1200), (0x1220, 0x1230), (0x12D0, 0x12A0), (0x1338, 0x1340)):
            if src <= cp < src + 8:
                cp = dst + (cp - src)
                break
        if cp == 0x12C9:  # ዉ
            cp = 0x12CD  # ው
        out.append(chr(cp))
    return "".join(out).lower()


def _kind(text: str) -> Optional[str]:
    low = text.lower()
    for kind, words in KIND_WORDS:
        if any(w in low for w in words):
            return kind
    return None


def parse_leave(text: str) -> Optional[LeaveRequest]:
    """Return the leave described by a group message, or None if it isn't a leave message."""
    if not text or len(text) > 160:
        return None
    kind = _kind(text)
    if kind is None:
        return None
    low = text.lower()

    days: float = 1
    part = None
    if "ግማሽ" in text or "half" in low:
        days = 0.5
    if any(w in text for w in ("ከሰዓት", "ከሰአት", "ከሰዐት", "ከሠዓት")) or "afternoon" in low:
        days, part = 0.5, "pm"
    elif days == 0.5 and any(w in text for w in ("ጠዋት", "ጧት")) or "morning" in low:
        days, part = 0.5, "am"
    m = re.search(r"(\d+)\s*(?:ቀን|ቀናት|day)", low)
    if m:
        days = float(m.group(1))
    else:
        for word, n in AMHARIC_NUMBERS.items():
            if re.search(word + r"\s*(?:ቀን|ቀናት)", text):
                days = float(n)
    start_offset = 0
    if "ዛሬ" in text and "ነገ" in text or "today and tomorrow" in low:
        days = max(days, 2)
    elif "ነገ" in text or "tomorrow" in low:
        start_offset = 1

    all_kind_words = {w for _, ws in KIND_WORDS for w in ws}
    names = []
    for tok in SEPARATORS.split(text):
        t = tok.strip()
        if not t or DIGITS.fullmatch(t) or t.lower() in FILLER or t in AMHARIC_NUMBERS:
            continue
        # drop the leave word itself, also when glued to a name ("ዛዛ..........እረፍት" is split above)
        if any(w == t.lower() or (len(w) > 2 and w in t.lower() and len(t) - len(w) <= 1) for w in all_kind_words):
            continue
        if any(t.startswith(p) and t[len(p):] in all_kind_words for p in ("የ", "ለ")):
            continue
        names.append(t)
    return LeaveRequest(kind, days, part, start_offset, names)


class NameIndex:
    """Look people up by nickname, first name or full name."""

    def __init__(self, members: Iterable[dict]):
        self._map: Dict[str, Optional[int]] = {}
        for m in members:
            keys = set()
            name = (m.get("name") or "").strip()
            if name:
                keys.add(name)
                keys.add(name.split()[0])
            for a in (m.get("aliases") or "").split(","):
                if a.strip():
                    keys.add(a.strip())
            for k in keys:
                k = normalize(k)
                if len(k) < 2:
                    continue
                # A nickname shared by two people is ambiguous: leave it for review.
                if k in self._map and self._map[k] != m["user_id"]:
                    self._map[k] = None
                else:
                    self._map[k] = m["user_id"]

    def find(self, name: str) -> Optional[int]:
        return self._map.get(normalize(name))

    def resolve(self, names: List[str]) -> List[Tuple[Optional[int], str]]:
        """Turn the names written in a message into people: [(user_id or None, name as written)].

        "ስምኦን ተገኝ" is one person (first name + surname); "ሴና እና ድሪባ" is two.
        Names nobody is known by come back with user_id None, for review.
        """
        if not names:
            return []
        whole = " ".join(names)
        if self.find(whole):
            return [(self.find(whole), whole)]
        out: List[Tuple[Optional[int], str]] = []
        unmatched: List[str] = []
        prev_matched = False
        i = 0
        while i < len(names):
            two = " ".join(names[i:i + 2]) if i + 1 < len(names) else None
            uid, used = (self.find(two), 2) if two and self.find(two) else (self.find(names[i]), 1)
            if uid:
                if unmatched:
                    out.append((None, " ".join(unmatched)))
                    unmatched = []
                out.append((uid, " ".join(names[i:i + used])))
                prev_matched = True
                i += used
                continue
            if not prev_matched:  # a name after a matched one is taken as their surname
                unmatched.append(names[i])
            i += 1
        if unmatched:
            out.append((None, " ".join(unmatched)))
        return out


def working_days(start: date, days: float) -> List[tuple]:
    """[(date, fraction)] for a leave of `days` working days (Sundays skipped)."""
    out = []
    remaining = days
    d = start
    while remaining > 0:
        if d.weekday() != 6:
            frac = 0.5 if remaining < 1 else 1.0
            out.append((d, frac))
            remaining -= frac
        d += timedelta(days=1)
    return out
