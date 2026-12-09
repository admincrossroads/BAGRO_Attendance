"""End to end: fake Telegram webhook calls -> dashboard pages."""
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app import config
from app.attendance import Event, build_day
from app.main import app

TZ = config.TZ
SECRET = {"X-Telegram-Bot-Api-Secret-Token": config.WEBHOOK_SECRET}
LOGIN = {"username": "admin", "password": "pw"}
CHAT = -1001234
_msg_id = 0


def send(client, user_id, first, text, when, last=None, edited_id=None):
    global _msg_id
    _msg_id += 1
    msg = {
        "message_id": edited_id or _msg_id,
        "from": {
            "id": user_id,
            "is_bot": False,
            "first_name": first,
            "username": f"{first.lower()}_{user_id}",
            **({"last_name": last} if last else {}),
        },
        "chat": {"id": CHAT, "type": "supergroup", "title": "B-Agro"},
        "date": int(when.timestamp()),
        "text": text,
    }
    key = "edited_message" if edited_id else "message"
    r = client.post("/telegram/webhook", json={"update_id": _msg_id, key: msg}, headers=SECRET)
    assert r.status_code == 200
    return msg["message_id"]


def t(day, h, m):
    return datetime(2026, 12, day, h, m, tzinfo=TZ)


def test_full_flow():
    with TestClient(app) as client:
        # rejected without the secret
        assert client.post("/telegram/webhook", json={}).status_code == 403

        # The sample messages from the group, plus a lunch break for Samii on the 9th
        send(client, 1, "Samii", "መግቢያ", t(8, 8, 5))
        send(client, 2, "Simon", "መግቢያ", t(8, 8, 40), last="tegegn Bagro")
        send(client, 3, "Zahzah", "መግቢያ", t(8, 8, 10), last="bagro")
        send(client, 1, "Samii", "መውጫ", t(8, 16, 57))
        send(client, 2, "Simon", "መውጫ", t(8, 17, 2), last="tegegn Bagro")
        send(client, 3, "Zahzah", "መውጫ 4:45", t(8, 17, 27), last="bagro")
        send(client, 1, "Samii", "መግቢያ", t(9, 8, 2))
        send(client, 4, "Sena", "መግቢያ", t(9, 8, 5))
        send(client, 3, "Zahzah", "መግቢያ", t(9, 8, 10), last="bagro")
        send(client, 5, "Dereba", "መግቢያ|", t(9, 8, 16), last="B-Agro")
        send(client, 1, "Samii", "መውጫ", t(9, 12, 30))
        send(client, 1, "Samii", "መግቢያ", t(9, 13, 30))
        send(client, 1, "Samii", "መውጫ", t(9, 17, 30))
        send(client, 4, "Sena", "random chat", t(9, 9, 0))
        # edited message: Sena fixes a typo'd check-out
        mid = send(client, 4, "Sena", "መውጫ", t(9, 17, 0))
        send(client, 4, "Sena", "መውጫ 5:15", t(9, 17, 0), edited_id=mid)

        # not signed in: sent to the sign-in page
        r = client.get("/?d=2026-12-08", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
        r = client.post("/login", data={**LOGIN, "next": "/?d=2026-12-08"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/?d=2026-12-08"
        day8 = client.get("/?d=2026-12-08")
        assert day8.status_code == 200
        assert "4:45 PM" in day8.text  # Zahzah's written time
        assert "Simon tegegn Bagro" in day8.text

        day9 = client.get("/?d=2026-12-09")
        assert "12:30 PM" in day9.text and "1:30 PM" in day9.text  # Samii's lunch
        assert "8h 28m" in day9.text  # 8:02-12:30 + 13:30-17:30
        assert "5:15 PM" in day9.text  # Sena's edited check-out

        assert client.get("/month?m=2026-12").status_code == 200
        assert client.get("/member/1?m=2026-12").status_code == 200
        assert client.get("/members").status_code == 200
        log = client.get("/log?d=2026-12-09")
        assert "random chat" not in log.text

        csv = client.get("/export.csv?m=2026-12")
        assert csv.status_code == 200
        text = csv.content.decode("utf-8-sig")
        assert "2026-12-09,Samii,1,@samii_1,8:02 AM,12:30 PM,1:30 PM,5:30 PM,8.47,0," in text

        # names come with @username and Telegram ID everywhere
        assert "@samii_1" in day9.text and "ID 1" in day9.text
        assert "@samii_1" in log.text
        month = client.get("/month?m=2026-12")
        assert "@zahzah_3" in month.text and "ID 3" in month.text

        # importing history (no username) must not erase a known username
        from app import db
        db.save_event(chat_id=CHAT, message_id=9999, user_id=1, name="Samii", username=None, kind="in",
                      sent=t(1, 8, 0), happened=t(1, 8, 0), reported=False, text="መግቢያ")
        assert db.get_member(1)["username"] == "samii_1"


def test_today_statuses():
    now = t(9, 13, 0)
    lunch = build_day(now.date(), [Event("in", t(9, 8, 0)), Event("out", t(9, 12, 30))], now)
    assert lunch.status == "lunch" and lunch.lunch == (t(9, 12, 30), None)
    working = build_day(now.date(), [Event("in", t(9, 8, 0))], now)
    assert working.status == "in" and working.worked == timedelta(hours=5)
    assert build_day(now.date(), [], now).status == "absent"


def test_past_day_missing_checkout():
    now = t(10, 9, 0)
    d = build_day(t(9, 0, 0).date(), [Event("in", t(9, 8, 0))], now)
    assert "no check-out" in d.flags and d.worked == timedelta()


def test_duplicate_messages():
    now = t(10, 9, 0)
    d = build_day(
        t(9, 0, 0).date(),
        [Event("in", t(9, 8, 0)), Event("in", t(9, 8, 5)), Event("out", t(9, 17, 0)), Event("out", t(9, 17, 10))],
        now,
    )
    assert d.arrival == t(9, 8, 0) and d.departure == t(9, 17, 10) and not d.breaks


def test_lunch_checkout_is_first_message_of_the_day():
    """The bot joined after the morning check-ins: the first message it sees is the lunch check-out."""
    day = t(10, 0, 0).date()
    out_lunch = [Event("out", t(10, 12, 30))]

    at_lunch = build_day(day, out_lunch, now=t(10, 12, 45))
    assert at_lunch.present and at_lunch.status == "lunch"
    assert at_lunch.lunch == (t(10, 12, 30), None)
    assert at_lunch.arrival is None and not at_lunch.late
    assert "no check-in" in at_lunch.flags

    back = build_day(day, out_lunch + [Event("in", t(10, 13, 30))], now=t(10, 14, 0))
    assert back.status == "in" and back.lunch == (t(10, 12, 30), t(10, 13, 30))
    assert back.worked == timedelta(minutes=30)  # only the known afternoon time

    home = build_day(day, out_lunch + [Event("in", t(10, 13, 30)), Event("out", t(10, 17, 30))], now=t(10, 18, 0))
    assert home.status == "left" and home.departure == t(10, 17, 30)
    assert home.worked == timedelta(hours=4)


def test_pages_render_with_a_day_missing_its_check_in():
    with TestClient(app) as client:
        client.post("/login", data={"username": "admin", "password": "pw"})
        send(client, 77, "Lunchfirst", "መውጫ", t(10, 12, 30))
        send(client, 77, "Lunchfirst", "መግቢያ", t(10, 13, 30))
        page = client.get("/?d=2026-12-10")
        assert page.status_code == 200
        assert "12:30 PM" in page.text and "1:30 PM" in page.text and "no check-in" in page.text
        for url in ("/month?m=2026-12", "/member/77?m=2026-12", "/log?d=2026-12-10", "/export.csv?m=2026-12"):
            assert client.get(url).status_code == 200, url
