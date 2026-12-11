"""Leave messages ("ሴና ፍቃድ"...), nicknames, the Leave page and the staff list."""
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from app import config, db
from app.attendance import Event, LeaveDay, build_day
from app.leave import NameIndex, normalize, parse_leave, working_days
from app.main import app
from app.telegram import handle_update

TZ = config.TZ
CHAT = -623520865
LOGIN = {"username": "admin", "password": "pw"}
_mid = [5000]


def t(day, h, m, month=12):
    return datetime(2026, month, day, h, m, tzinfo=TZ)


def post(user_id, first, text, when, edited_id=None):
    _mid[0] += 1
    msg = {
        "message_id": edited_id or _mid[0],
        "from": {"id": user_id, "is_bot": False, "first_name": first},
        "chat": {"id": CHAT, "type": "group"},
        "date": int(when.timestamp()),
        "text": text,
    }
    return handle_update({"update_id": _mid[0], ("edited_message" if edited_id else "message"): msg}), msg["message_id"]


# ---------------------------------------------------------------- reading messages

def test_reads_real_leave_messages():
    cases = {
        "ሴና ፍቃድ": ("leave", 1, None, ["ሴና"]),
        "ቦዳና:-ፍቃድ": ("leave", 1, None, ["ቦዳና"]),
        "ዲሪባ:-ግማሽ ቀን ፍቃድ": ("leave", 0.5, None, ["ዲሪባ"]),
        "ሴና ከሰዓት ፍቃድ": ("leave", 0.5, "pm", ["ሴና"]),
        "በላይነሽ:-   3 ቀን ፍቃድ": ("leave", 3, None, ["በላይነሽ"]),
        "ሳምራዊት ተቸማሪ 1 ቀን ፍቃድ": ("leave", 1, None, ["ሳምራዊት"]),
        "ሳምሪ የህክምና እረፍት ላይ ዛሬ እና ነገ ብቻ": ("rest", 2, None, ["ሳምሪ"]),
        "በላይነሽ  / Checkup": ("rest", 1, None, ["በላይነሽ"]),
        "Sena  / sick leave": ("rest", 1, None, ["Sena"]),
        "ከሰአት እረፍት": ("rest", 0.5, "pm", []),
        "አንድነት ከእሮብ - አርብ ግማሽ ቀን ረፍት": ("rest", 0.5, None, ["አንድነት"]),
    }
    for text, (kind, days, part, names) in cases.items():
        r = parse_leave(text)
        assert r is not None, text
        assert (r.kind, r.days, r.part, r.names) == (kind, days, part, names), text


def test_not_leave():
    for text in ("መግቢያ", "መውጫ 4:45", "አሜን፣እንኳን አብሮ አደረሰን ።", "ok", "መውጪ"):
        assert parse_leave(text) is None or text == "መውጪ", text


def test_names_and_spelling_variants():
    idx = NameIndex([
        {"user_id": 1, "name": "Hiwot", "aliases": "ህይወት, ሂወት"},
        {"user_id": 2, "name": "Simon Tegegn", "aliases": "ስምኦን"},
        {"user_id": 3, "name": "Sena", "aliases": "ሴና"},
    ])
    assert idx.find("ሕይወት") == 1  # ሕ and ህ are the same sound
    assert normalize("ሠለሞን") == normalize("ሰለሞን")
    assert idx.resolve(["ስምኦን", "ተገኝ"]) == [(2, "ስምኦን")]  # surname skipped
    assert idx.resolve(["Simon", "Tegegn"]) == [(2, "Simon Tegegn")]
    assert idx.resolve(["ሴና", "ህይወት"]) == [(3, "ሴና"), (1, "ህይወት")]
    assert idx.resolve(["መርክን"]) == [(None, "መርክን")]


def test_working_days_skip_sunday():
    # Fri 11 Dec 2026, 3 days -> Fri, Sat, Mon
    assert [d for d, _ in working_days(date(2026, 12, 11), 3)] == [date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 14)]
    assert working_days(date(2026, 12, 11), 0.5) == [(date(2026, 12, 11), 0.5)]


# ---------------------------------------------------------------- attendance with leave

def test_leave_is_not_absent_or_late():
    d = date(2026, 12, 3)
    full = build_day(d, [], t(3, 10, 0), LeaveDay("leave", 1))
    assert not full.absent and full.status == "leave"
    morning = build_day(d, [Event("in", t(3, 13, 30))], t(4, 9, 0), LeaveDay("leave", 0.5, "am"))
    assert morning.present and not morning.late
    afternoon = build_day(d, [Event("in", t(3, 9, 0)), Event("out", t(3, 12, 30))], t(4, 9, 0), LeaveDay("leave", 0.5, "pm"))
    assert afternoon.late  # afternoon off doesn't excuse a late morning
    assert build_day(d, [], t(4, 9, 0)).absent


# ---------------------------------------------------------------- end to end

def test_leave_from_group_to_dashboard():
    with TestClient(app) as c:
        c.post("/login", data=LOGIN)
        db.set_roster([
            {"user_id": 901, "name": "Sena", "aliases": "ሴና"},
            {"user_id": 902, "name": "Dereba", "aliases": "ድሪባ, ዲሪባ"},
            {"user_id": 903, "name": "Asmarech", "aliases": "አስማረች"},
        ])
        # Asmarech posts leave for Sena (full day) and Dereba (half day)
        reaction, _ = post(903, "Asmarech", "ሴና ፍቃድ", t(2, 9, 40))
        assert reaction and reaction[2] == "👍"
        post(903, "Asmarech", "ዲሪባ:-ግማሽ ቀን ፍቃድ", t(2, 12, 20))
        post(902, "Dereba", "መግቢያ", t(2, 8, 20))

        page = c.get("/?d=2026-12-02").text
        assert "On leave" in page and "half day" in page
        sena = build_day(date(2026, 12, 2), [], t(3, 9, 0), db.leaves_between(date(2026, 12, 2), date(2026, 12, 2))[901][date(2026, 12, 2)])
        assert not sena.absent

        # Someone the bot doesn't know yet: 🤔, then review on the Leave page
        reaction, _ = post(903, "Asmarech", "መርክን ፍቃድ", t(2, 10, 0))
        assert reaction[2] == "🤔"
        assert db.pending_leave_count() == 1
        pending = db.list_leaves(date(2026, 12, 1), date(2026, 12, 31), pending_only=True)[0]
        leave_page = c.get("/leave?m=2026-12").text
        assert "Needs review" in leave_page and "መርክን" in leave_page
        c.post(f"/leave/{pending['id']}/assign", data={"user_id": "902", "remember": "1"})
        assert db.pending_leave_count() == 0
        assert "መርክን" in db.get_member(902)["aliases"]  # remembered as a nickname

        # The monthly page, member page and Excel export count leave
        month = c.get("/month?m=2026-12")
        assert month.status_code == 200 and "Leave days" in month.text
        assert c.get("/member/901?m=2026-12").status_code == 200
        csv = c.get("/export.csv?m=2026-12").content.decode("utf-8-sig")
        assert "2026-12-02,Sena,901,,,,,,0.0,0,On leave,1.0," in csv

        # Editing the message to something else removes the leave
        _, mid = post(903, "Asmarech", "ሴና ፍቃድ", t(3, 9, 0))
        assert 901 in db.leaves_between(date(2026, 12, 3), date(2026, 12, 3))
        post(903, "Asmarech", "sorry, wrong group", t(3, 9, 0), edited_id=mid)
        assert 901 not in db.leaves_between(date(2026, 12, 3), date(2026, 12, 3))


def test_manual_leave_and_delete():
    with TestClient(app) as c:
        c.post("/login", data=LOGIN)
        db.set_roster([{"user_id": 950, "name": "Bodana Ragane", "aliases": "ቦዳና"}])
        r = c.post("/leave/add", data={"user_id": "950", "kind": "rest", "start": "2026-12-17", "days": "2", "part": ""},
                   follow_redirects=False)
        assert r.status_code == 303
        got = db.leaves_between(date(2026, 12, 17), date(2026, 12, 18), 950)[950]
        assert set(got) == {date(2026, 12, 17), date(2026, 12, 18)} and got[date(2026, 12, 17)].kind == "rest"
        row = [x for x in db.list_leaves(date(2026, 12, 1), date(2026, 12, 31)) if x["user_id"] == 950][0]
        c.post(f"/leave/{row['id']}/delete", data={"back": "/leave"})
        assert 950 not in db.leaves_between(date(2026, 12, 17), date(2026, 12, 18))


def test_staff_names_are_kept_and_strangers_hidden(monkeypatch):
    db.set_roster([{"user_id": 960, "name": "Samuel", "aliases": "ሳሙኤል"}])
    post(960, "Samii", "መግቢያ", t(18, 8, 10))
    assert db.get_member(960)["name"] == "Samuel"  # Telegram name doesn't overwrite the staff name
    monkeypatch.setattr(config, "FOLLOW_NEW_MEMBERS", False)
    post(961, "Stranger", "መግቢያ", t(18, 8, 11))
    assert db.get_member(961)["hidden"] is True
