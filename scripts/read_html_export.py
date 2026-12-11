"""Read a Telegram Desktop *HTML* chat export (messages.html, messages2.html, ...).

The HTML export has no Telegram user IDs, only the display names as the
exporting account saw them, so senders are identified by name here.

Times: every timestamp is written in the exporting computer's local time, but
labelled with the offset that applied on the day of the export (for example
always "GMT-08:00", even for summer dates that were really -07:00). Pass
source_tz (e.g. "America/Los_Angeles") to read them with daylight saving applied.
"""
import html
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional
from zoneinfo import ZoneInfo

from app import config

MSG_START = re.compile(r'<div class="message (default|service)[^"]*" id="message(-?\d+)">')
DATE = re.compile(r'class="pull_right date details" title="(\d\d)\.(\d\d)\.(\d{4}) (\d\d):(\d\d):(\d\d) (?:GMT|UTC)([+-]\d\d):?(\d\d)"')
FROM = re.compile(r'<div class="from_name">\s*(.*?)\s*</div>', re.S)
TEXT = re.compile(r'<div class="text">\s*(.*?)\s*</div>', re.S)
TAG = re.compile(r"<[^>]+>")


@dataclass
class Message:
    id: int
    sender: str
    sent: datetime  # local Ethiopian time
    text: str
    page: str


def _clean(fragment: str) -> str:
    fragment = fragment.replace("<br>", "\n")
    return html.unescape(TAG.sub("", fragment)).strip()


def _pages(folder: Path):
    def key(p: Path):
        m = re.match(r"messages(\d*)\.html$", p.name)
        return int(m.group(1) or 1)

    return sorted(folder.glob("messages*.html"), key=key)


def read(folder: Path, source_tz: Optional[str] = None) -> Iterator[Message]:
    """Yield every ordinary message in chat order."""
    zone = ZoneInfo(source_tz) if source_tz else None
    last_sender: Optional[str] = None
    for page in _pages(folder):
        doc = page.read_text(encoding="utf-8")
        starts = list(MSG_START.finditer(doc))
        for i, m in enumerate(starts):
            chunk = doc[m.end(): starts[i + 1].start() if i + 1 < len(starts) else len(doc)]
            if m.group(1) == "service":
                continue
            # Forwarded and replied-to parts contain other people's names/text: cut them off.
            own = re.split(r'<div class="(?:forwarded body|reply_to details)"', chunk, maxsplit=1)
            head = own[0]
            d = DATE.search(chunk)
            if not d:
                continue
            dd, mm, yyyy, hh, mi, ss, oh, om = d.groups()
            if zone:
                stamp = datetime.fromisoformat(f"{yyyy}-{mm}-{dd}T{hh}:{mi}:{ss}").replace(tzinfo=zone)
            else:
                stamp = datetime.fromisoformat(f"{yyyy}-{mm}-{dd}T{hh}:{mi}:{ss}{oh}:{om}")
            f = FROM.search(head)
            if f:
                last_sender = _clean(f.group(1))
            if last_sender is None:
                continue
            is_forward = len(own) > 1 and "forwarded body" in chunk[len(head): len(head) + 40]
            t = TEXT.search(chunk if not is_forward else head)
            text = _clean(t.group(1)) if t else ""
            yield Message(int(m.group(2)), last_sender, stamp.astimezone(config.TZ), text, page.name)
