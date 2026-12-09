from datetime import datetime

from app.config import TZ
from app.parser import classify, parse


def at(h, m, day=9):
    return datetime(2026, 12, day, h, m, tzinfo=TZ)


def test_classify():
    assert classify("መግቢያ") == "in"
    assert classify("መግቢያ|") == "in"
    assert classify("  መውጫ ") == "out"
    assert classify("hello") is None
    assert classify("መግቢያ መውጫ") is None
    assert classify("ዛሬ መግቢያ ላይ ስብሰባ አለ፣ ሁላችሁም በሰዓቱ እንድትገኙ እናሳስባለን") is None


def test_plain_message_uses_send_time():
    p = parse("መግቢያ", at(8, 2))
    assert p.kind == "in" and p.event_time == at(8, 2) and not p.reported


def test_written_time_pm():
    # Zahzah: sent 5:27 PM, wrote 4:45 -> left at 4:45 PM
    p = parse("መውጫ 4:45", at(17, 27, day=8))
    assert p.kind == "out" and p.event_time == at(16, 45, day=8) and p.reported


def test_written_time_ethiopian_clock():
    # Ethiopian 2:00 in the morning = 8:00 AM
    p = parse("መግቢያ 2:00", at(8, 20))
    assert p.event_time == at(8, 0)


def test_written_time_slightly_ahead():
    p = parse("መውጫ 5:30", at(17, 27))
    assert p.event_time == at(17, 30)


def test_nonsense_time_falls_back_to_send_time():
    p = parse("መውጫ 99:99", at(17, 0))
    assert p.event_time == at(17, 0) and not p.reported
