"""Web service: Telegram webhook + attendance dashboard."""
import calendar
import csv
import io
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from urllib.parse import parse_qs, quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, config, db
from .attendance import build_day, fmt_duration, fmt_time
from .auth import LoginRequired, require_login
from .leave import KINDS as LEAVE_KINDS
from .telegram import handle_update, react, register_webhook

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("attendance")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    try:
        await register_webhook()
    except Exception:  # never block the dashboard because Telegram is unreachable
        log.exception("Could not register webhook")
    yield


app = FastAPI(title="B-Agro Attendance", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
def _clock(request: Request) -> dict:
    current = datetime.now(config.TZ)
    ctx = {"now": current, "today": current.date(), "pending_leave": 0}
    if request.url.path != "/login":
        try:
            ctx["pending_leave"] = db.pending_leave_count()
        except Exception:  # the badge is a nicety; never break a page over it
            log.exception("Could not count pending leave")
    return ctx


templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"), context_processors=[_clock])
templates.env.filters["t"] = fmt_time
templates.env.filters["dur"] = fmt_duration

# Day timeline bars run from 6:00 to 20:00.
TL_START, TL_END = 6 * 60, 20 * 60


def timeline_pos(t) -> float:
    """Position of a time on the day timeline, in percent."""
    if t is None:
        t = datetime.now(config.TZ)
    if hasattr(t, "hour"):
        mins = t.hour * 60 + t.minute
    else:
        mins = t
    return round(min(max((mins - TL_START) / (TL_END - TL_START), 0), 1) * 100, 2)


templates.env.globals.update(tl=timeline_pos, config=config, asset_version="4", leave_kinds=LEAVE_KINDS)


# ---------------------------------------------------------------- Telegram

@app.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> dict:
    got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not config.WEBHOOK_SECRET or not secrets.compare_digest(got, config.WEBHOOK_SECRET):
        raise HTTPException(403)
    try:
        reaction = handle_update(await request.json())
        if reaction:
            await react(*reaction)
    except Exception:  # answer 200 anyway so Telegram doesn't retry a bad message forever
        log.exception("Failed to handle update")
    return {"ok": True}


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


# ---------------------------------------------------------------- Dashboard auth

@app.exception_handler(LoginRequired)
async def to_login(_request: Request, exc: LoginRequired):
    target = "/login" if exc.next_url in ("/", "") else f"/login?next={quote(exc.next_url, safe='')}"
    return RedirectResponse(target, status_code=303)


def login_page(request: Request, next_url: str, error: str = "", user: str = "", status: int = 200):
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "next": next_url,
            "error": error,
            "user": user,
            "configured": bool(config.DASHBOARD_PASSWORD),
        },
        status_code=status,
    )


@app.get("/login")
def login_form(request: Request, next: Optional[str] = None):
    next_url = auth.safe_next(next)
    if auth.read_token(request.cookies.get(auth.COOKIE)):
        return RedirectResponse(next_url, status_code=303)
    return login_page(request, next_url)


@app.post("/login")
async def login_submit(request: Request):
    form = parse_qs((await request.body()).decode("utf-8", "replace"))
    user = form.get("username", [""])[0]
    password = form.get("password", [""])[0]
    next_url = auth.safe_next(form.get("next", ["/"])[0])
    ip = auth.client_ip(request)

    if not config.DASHBOARD_PASSWORD:
        return login_page(request, next_url, status=503)
    wait = auth.locked_for(ip)
    if wait:
        mins = max(1, round(wait / 60))
        return login_page(request, next_url, f"Too many wrong attempts. Try again in {mins} minute{'s' if mins > 1 else ''}.", user, 429)
    if not auth.check_password(user, password):
        auth.record_failure(ip)
        log.warning("Failed dashboard login from %s", ip)
        return login_page(request, next_url, "Wrong username or password.", user, 401)

    auth.clear_failures(ip)
    resp = RedirectResponse(next_url, status_code=303)
    resp.set_cookie(
        auth.COOKIE,
        auth.make_token(config.DASHBOARD_USER),
        max_age=auth.SESSION_SECONDS,
        httponly=True,
        samesite="lax",
        secure=auth.is_https(request),
    )
    return resp


@app.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE)
    return resp


# ---------------------------------------------------------------- Helpers

def now() -> datetime:
    return datetime.now(config.TZ)


def parse_day(d: Optional[str]) -> date:
    try:
        return date.fromisoformat(d) if d else now().date()
    except ValueError:
        return now().date()


def parse_month(m: Optional[str]) -> date:
    try:
        return datetime.strptime(m, "%Y-%m").date() if m else now().date().replace(day=1)
    except ValueError:
        return now().date().replace(day=1)


def month_days(first: date):
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    end = min(last, now().date())
    d = first
    while d <= end:
        yield d
        d += timedelta(days=1)


def shift_month(first: date, n: int) -> date:
    y, m = divmod(first.month - 1 + n, 12)
    return date(first.year + y, m + 1, 1)


def summarize(days) -> dict:
    present = [d for d in days if d.present]
    arrivals = [d.arrival for d in present if d.arrival]  # skip days with no check-in
    avg_arrival = None
    if arrivals:
        secs = sum(a.hour * 3600 + a.minute * 60 for a in arrivals) // len(arrivals)
        avg_arrival = datetime.combine(date.today(), datetime.min.time(), tzinfo=config.TZ) + timedelta(seconds=secs)
    total = sum((d.worked for d in present), timedelta())
    return {
        "days_present": len(present),
        "total": total,
        "avg_day": total / len(present) if present else timedelta(),
        "avg_arrival": avg_arrival,
        "late_days": sum(1 for d in present if d.late),
        "flag_days": sum(1 for d in days if d.flags),
        "leave_days": sum(d.leave.fraction for d in days if d.leave),
        "absent_days": sum(1 for d in days if d.absent and d.work_date.weekday() != 6 and d.work_date < now().date()),
    }


async def form_data(request: Request) -> dict:
    """Read a submitted HTML form (no extra dependency needed)."""
    raw = parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True)
    return {k: v[0] for k, v in raw.items()}


# ---------------------------------------------------------------- Pages

@app.get("/", dependencies=[Depends(require_login)])
def day_view(request: Request, d: Optional[str] = None):
    day = parse_day(d)
    evs = db.events_between(day, day)
    lv = db.leaves_between(day, day)
    rows = []
    for m in db.list_members():
        uid = m["user_id"]
        info = build_day(day, evs.get(uid, {}).get(day, []), now(), lv.get(uid, {}).get(day))
        rows.append({"member": m, "day": info})
    rows.sort(key=lambda r: (not r["day"].present, not r["day"].leave, r["day"].arrival or now(), r["member"]["name"].lower()))
    is_today = day == now().date()
    counts = {
        "total": len(rows),
        "present": sum(1 for r in rows if r["day"].present),
        "in": sum(1 for r in rows if r["day"].status == "in"),
        "lunch": sum(1 for r in rows if r["day"].status == "lunch"),
        "left": sum(1 for r in rows if r["day"].status == "left"),
        "absent": sum(1 for r in rows if r["day"].absent),
        "leave": sum(1 for r in rows if r["day"].leave),
        "late": sum(1 for r in rows if r["day"].late),
    }
    return templates.TemplateResponse(
        request,
        "day.html",
        {
            "rows": rows,
            "day": day,
            "is_today": is_today,
            "counts": counts,
            "prev": day - timedelta(days=1),
            "next": day + timedelta(days=1) if not is_today else None,
            "config": config,
            "nav": "day",
        },
    )


@app.get("/month", dependencies=[Depends(require_login)])
def month_view(request: Request, m: Optional[str] = None):
    first = parse_month(m)
    days = list(month_days(first))
    rows = []
    if days:
        evs = db.events_between(days[0], days[-1])
        lv = db.leaves_between(days[0], days[-1])
        for mem in db.list_members():
            mine, my_leave = evs.get(mem["user_id"], {}), lv.get(mem["user_id"], {})
            built = [build_day(d, mine.get(d, []), now(), my_leave.get(d)) for d in days]
            rows.append({"member": mem, "s": summarize(built), "days": {b.work_date: b for b in built}})
    rows.sort(key=lambda r: r["member"]["name"].lower())
    return templates.TemplateResponse(
        request,
        "month.html",
        {
            "rows": rows,
            "days": days,
            "first": first,
            "prev": shift_month(first, -1),
            "next": shift_month(first, 1) if shift_month(first, 1) <= now().date() else None,
            "nav": "month",
        },
    )


@app.get("/member/{user_id}", dependencies=[Depends(require_login)])
def member_view(request: Request, user_id: int, m: Optional[str] = None):
    mem = db.get_member(user_id)
    if not mem:
        raise HTTPException(404)
    first = parse_month(m)
    days = list(month_days(first))
    built = []
    if days:
        mine = db.events_between(days[0], days[-1], user_id).get(user_id, {})
        my_leave = db.leaves_between(days[0], days[-1], user_id).get(user_id, {})
        built = [build_day(d, mine.get(d, []), now(), my_leave.get(d)) for d in days]
    return templates.TemplateResponse(
        request,
        "member.html",
        {
            "member": mem,
            "days": list(reversed(built)),
            "s": summarize(built),
            "first": first,
            "prev": shift_month(first, -1),
            "next": shift_month(first, 1) if shift_month(first, 1) <= now().date() else None,
            "nav": "month",
        },
    )


@app.post("/member/{user_id}/hide", dependencies=[Depends(require_login)])
def member_hide(user_id: int, hidden: int = 1):
    db.set_hidden(user_id, bool(hidden))
    return RedirectResponse("/members", status_code=303)


@app.post("/member/{user_id}/aliases", dependencies=[Depends(require_login)])
async def member_aliases(request: Request, user_id: int):
    form = await form_data(request)
    db.set_aliases(user_id, form.get("aliases", ""), form.get("name"))
    db.rematch_pending()
    return RedirectResponse(f"/members#m{user_id}", status_code=303)


@app.get("/members", dependencies=[Depends(require_login)])
def members_view(request: Request):
    return templates.TemplateResponse(
        request, "members.html", {"members": db.list_members(include_hidden=True), "nav": "members"}
    )


@app.get("/log", dependencies=[Depends(require_login)])
def log_view(request: Request, d: Optional[str] = None):
    day = parse_day(d)
    rows = db.raw_events(day)
    for r in rows:
        r["sent"] = datetime.fromtimestamp(r["sent_ts"], config.TZ)
        r["at"] = datetime.fromtimestamp(r["event_ts"], config.TZ)
    return templates.TemplateResponse(
        request,
        "log.html",
        {
            "rows": rows,
            "day": day,
            "prev": day - timedelta(days=1),
            "next": day + timedelta(days=1) if day < now().date() else None,
            "nav": "log",
        },
    )


@app.get("/export.csv", dependencies=[Depends(require_login)])
def export_csv(m: Optional[str] = None):
    first = parse_month(m)
    days = list(month_days(first))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Name", "Telegram ID", "Username", "Check-in", "Lunch out", "Lunch back", "Check-out", "Hours worked", "Late (min)", "Leave", "Leave days", "Notes"])
    if days:
        evs = db.events_between(days[0], days[-1])
        lv = db.leaves_between(days[0], days[-1])
        for mem in db.list_members():
            mine, my_leave = evs.get(mem["user_id"], {}), lv.get(mem["user_id"], {})
            for d in days:
                b = build_day(d, mine.get(d, []), now(), my_leave.get(d))
                if not b.present and not b.flags and not b.leave:
                    continue
                lunch = b.lunch
                w.writerow([
                    d.isoformat(),
                    mem["name"],
                    mem["user_id"],
                    "@" + mem["username"] if mem["username"] else "",
                    fmt_time(b.arrival),
                    fmt_time(lunch[0]) if lunch else "",
                    fmt_time(lunch[1]) if lunch else "",
                    fmt_time(b.departure) if b.status != "lunch" else "",
                    round(b.worked.total_seconds() / 3600, 2),
                    int(b.late_by.total_seconds() // 60),
                    LEAVE_KINDS[b.leave.kind] if b.leave else "",
                    b.leave.fraction if b.leave else "",
                    "; ".join(b.flags),
                ])
    data = buf.getvalue().encode("utf-8-sig")  # BOM so Excel shows Amharic names correctly
    return Response(
        data,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="attendance-{first:%Y-%m}.csv"'},
    )


# ---------------------------------------------------------------- Leave

@app.get("/leave", dependencies=[Depends(require_login)])
def leave_view(request: Request, m: Optional[str] = None, saved: Optional[str] = None):
    first = parse_month(m)
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return templates.TemplateResponse(
        request,
        "leave.html",
        {
            "pending": db.list_leaves(first, last, pending_only=True),
            "rows": [r for r in db.list_leaves(first, last) if r["user_id"] is not None],
            "members": db.list_members(),
            "first": first,
            "prev": shift_month(first, -1),
            "next": shift_month(first, 1) if shift_month(first, 1) <= now().date() else None,
            "kinds": LEAVE_KINDS,
            "saved": saved,
            "nav": "leave",
        },
    )


@app.post("/leave/add", dependencies=[Depends(require_login)])
async def leave_add(request: Request):
    f = await form_data(request)
    try:
        uid = int(f["user_id"])
        start = date.fromisoformat(f["start"])
        days = float(f.get("days") or 1)
    except (KeyError, ValueError):
        raise HTTPException(400, "Choose a person, a start date and a number of days.")
    if not (0 < days <= 60):
        raise HTTPException(400, "Number of days must be between 0.5 and 60.")
    part = f.get("part") if days == 0.5 and f.get("part") in ("am", "pm") else None
    kind = f.get("kind") if f.get("kind") in LEAVE_KINDS else "leave"
    mem = db.get_member(uid)
    db.add_leave(user_id=uid, name_text=mem["name"] if mem else str(uid), kind=kind, start=start, days=days,
                 part=part, source="manual", text=f.get("note", "")[:300])
    return RedirectResponse(f"/leave?m={start:%Y-%m}&saved=added", status_code=303)


@app.post("/leave/{leave_id}/delete", dependencies=[Depends(require_login)])
async def leave_delete(request: Request, leave_id: int):
    f = await form_data(request)
    db.delete_leave(leave_id)
    return RedirectResponse(auth.safe_next(f.get("back")) or "/leave", status_code=303)


@app.post("/leave/{leave_id}/assign", dependencies=[Depends(require_login)])
async def leave_assign(request: Request, leave_id: int):
    f = await form_data(request)
    try:
        uid = int(f["user_id"])
    except (KeyError, ValueError):
        raise HTTPException(400, "Choose a person.")
    written = db.assign_leave(leave_id, uid)
    if f.get("remember") and written:
        mem = db.get_member(uid)
        if mem:
            db.set_aliases(uid, ",".join(filter(None, [mem.get("aliases") or "", written])))
            db.rematch_pending()
    return RedirectResponse(auth.safe_next(f.get("back")) or "/leave", status_code=303)
