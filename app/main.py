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

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from . import config, db
from .attendance import build_day, fmt_duration, fmt_time
from .telegram import handle_update, register_webhook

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
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["t"] = fmt_time
templates.env.filters["dur"] = fmt_duration
security = HTTPBasic()


# ---------------------------------------------------------------- Telegram

@app.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> dict:
    got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not config.WEBHOOK_SECRET or not secrets.compare_digest(got, config.WEBHOOK_SECRET):
        raise HTTPException(403)
    try:
        handle_update(await request.json())
    except Exception:  # answer 200 anyway so Telegram doesn't retry a bad message forever
        log.exception("Failed to handle update")
    return {"ok": True}


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


# ---------------------------------------------------------------- Dashboard auth

def require_login(creds: HTTPBasicCredentials = Depends(security)) -> None:
    if not config.DASHBOARD_PASSWORD:
        raise HTTPException(503, "Set the DASHBOARD_PASSWORD environment variable to open the dashboard.")
    ok = secrets.compare_digest(creds.username.encode(), config.DASHBOARD_USER.encode()) and secrets.compare_digest(
        creds.password.encode(), config.DASHBOARD_PASSWORD.encode()
    )
    if not ok:
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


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
    arrivals = [d.arrival for d in present]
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
    }


# ---------------------------------------------------------------- Pages

@app.get("/", dependencies=[Depends(require_login)])
def day_view(request: Request, d: Optional[str] = None):
    day = parse_day(d)
    evs = db.events_between(day, day)
    rows = []
    for m in db.list_members():
        info = build_day(day, evs.get(m["user_id"], {}).get(day, []), now())
        rows.append({"member": m, "day": info})
    rows.sort(key=lambda r: (not r["day"].present, r["day"].arrival or now(), r["member"]["name"].lower()))
    is_today = day == now().date()
    counts = {
        "total": len(rows),
        "present": sum(1 for r in rows if r["day"].present),
        "in": sum(1 for r in rows if r["day"].status == "in"),
        "lunch": sum(1 for r in rows if r["day"].status == "lunch"),
        "left": sum(1 for r in rows if r["day"].status == "left"),
        "absent": sum(1 for r in rows if not r["day"].present),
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
        for mem in db.list_members():
            mine = evs.get(mem["user_id"], {})
            built = [build_day(d, mine.get(d, []), now()) for d in days]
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
        built = [build_day(d, mine.get(d, []), now()) for d in days]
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
    w.writerow(["Date", "Name", "Telegram ID", "Username", "Check-in", "Lunch out", "Lunch back", "Check-out", "Hours worked", "Late (min)", "Notes"])
    if days:
        evs = db.events_between(days[0], days[-1])
        for mem in db.list_members():
            mine = evs.get(mem["user_id"], {})
            for d in days:
                b = build_day(d, mine.get(d, []), now())
                if not b.present and not b.flags:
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
                    "; ".join(b.flags),
                ])
    data = buf.getvalue().encode("utf-8-sig")  # BOM so Excel shows Amharic names correctly
    return Response(
        data,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="attendance-{first:%Y-%m}.csv"'},
    )
