"""Database tables and queries (works with Postgres in production and SQLite locally)."""
from datetime import date, datetime
from typing import Dict, List, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    and_,
    create_engine,
    delete,
    func,
    insert,
    inspect,
    or_,
    select,
    text,
    update,
)

from . import config
from .attendance import Event, LeaveDay
from .leave import NameIndex, working_days

def _sqlalchemy_url(url: str) -> str:
    if url.startswith("postgres://"):  # some hosts still hand out the old scheme
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _make_engine(url: str):
    url = _sqlalchemy_url(url)
    kwargs = {"pool_pre_ping": True, "future": True}
    if url.startswith("postgresql+psycopg://"):
        # Neon's pooler (PgBouncer, transaction mode) can hand each query a different
        # server connection, so don't let psycopg keep server-side prepared statements.
        kwargs["connect_args"] = {"prepare_threshold": None}
        kwargs["pool_recycle"] = 300  # Neon suspends idle computes; refresh old connections
    return create_engine(url, **kwargs)


engine = _make_engine(config.DATABASE_URL)
metadata = MetaData()

members = Table(
    "members",
    metadata,
    Column("user_id", BigInteger, primary_key=True),
    Column("name", String(200), nullable=False),
    Column("username", String(100)),
    Column("hidden", Boolean, nullable=False, default=False),
    # Other names people use for them in leave messages, comma separated (e.g. "ሴና, Sena").
    Column("aliases", Text),
    # True once the name was set by you: Telegram name changes no longer overwrite it.
    Column("name_locked", Boolean, nullable=False, default=False),
)

leaves = Table(
    "leaves",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", BigInteger, index=True),  # None until someone decides who it is
    Column("name_text", String(200), nullable=False),  # the name as written in the message
    Column("kind", String(10), nullable=False),  # leave / rest / outside
    Column("start_date", String(10), nullable=False, index=True),  # YYYY-MM-DD
    Column("end_date", String(10), nullable=False, index=True),  # last day covered
    Column("days", Float, nullable=False),  # 0.5, 1, 3 ...
    Column("part", String(2)),  # am / pm for half days
    Column("source", String(10), nullable=False),  # telegram / manual / import
    Column("chat_id", BigInteger),
    Column("message_id", BigInteger),
    Column("posted_by", BigInteger),  # who sent the message (or None for manual)
    Column("text", Text, nullable=False, default=""),
    Column("created_ts", BigInteger, nullable=False),
)

events = Table(
    "events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chat_id", BigInteger, nullable=False),
    Column("message_id", BigInteger, nullable=False),
    Column("user_id", BigInteger, nullable=False, index=True),
    Column("kind", String(3), nullable=False),  # in / out
    Column("sent_ts", BigInteger, nullable=False),  # unix seconds, when the message was sent
    Column("event_ts", BigInteger, nullable=False),  # unix seconds, when it actually happened
    Column("reported", Boolean, nullable=False, default=False),  # time was written in the message
    Column("work_date", String(10), nullable=False, index=True),  # YYYY-MM-DD, local
    Column("text", Text, nullable=False),
    UniqueConstraint("chat_id", "message_id", name="uq_chat_message"),
)


def _migrate(eng) -> None:
    """Add columns that newer versions need to tables created by older versions."""
    cols = {c["name"] for c in inspect(eng).get_columns("members")}
    with eng.begin() as conn:
        if "aliases" not in cols:
            conn.execute(text("ALTER TABLE members ADD COLUMN aliases TEXT"))
        if "name_locked" not in cols:
            conn.execute(text("ALTER TABLE members ADD COLUMN name_locked BOOLEAN NOT NULL DEFAULT FALSE"))


def init() -> None:
    """Create missing tables. Uses the direct (unpooled) connection when there is one."""
    if config.DATABASE_URL_UNPOOLED:
        direct = _make_engine(config.DATABASE_URL_UNPOOLED)
        try:
            metadata.create_all(direct)
            _migrate(direct)
        finally:
            direct.dispose()
    else:
        metadata.create_all(engine)
        _migrate(engine)


def upsert_member(conn, user_id: int, name: str, username: Optional[str]) -> None:
    row = conn.execute(select(members.c.name_locked).where(members.c.user_id == user_id)).first()
    if row:
        values = {} if row.name_locked else {"name": name}
        if username:  # the history import has no usernames: don't erase a known one
            values["username"] = username
        if values:
            conn.execute(update(members).where(members.c.user_id == user_id).values(**values))
    else:
        # Only people on the staff list are followed; anyone else waits on the Members page.
        conn.execute(insert(members).values(
            user_id=user_id, name=name, username=username, hidden=not config.FOLLOW_NEW_MEMBERS, name_locked=False))


def save_event(
    *,
    chat_id: int,
    message_id: int,
    user_id: int,
    name: str,
    username: Optional[str],
    kind: str,
    sent: datetime,
    happened: datetime,
    reported: bool,
    text: str,
    skip_duplicates: bool = False,
) -> bool:
    """Insert or replace (for edited messages) one event. Returns True if stored."""
    values = dict(
        user_id=user_id,
        kind=kind,
        sent_ts=int(sent.timestamp()),
        event_ts=int(happened.timestamp()),
        reported=reported,
        work_date=happened.astimezone(config.TZ).date().isoformat(),
        text=text[:500],
    )
    with engine.begin() as conn:
        if skip_duplicates:  # used by the history import
            dup = conn.execute(
                select(events.c.id).where(
                    and_(
                        events.c.user_id == user_id,
                        events.c.sent_ts == values["sent_ts"],
                        events.c.kind == kind,
                    )
                )
            ).first()
            if dup:
                return False
        upsert_member(conn, user_id, name, username)
        where = and_(events.c.chat_id == chat_id, events.c.message_id == message_id)
        if conn.execute(select(events.c.id).where(where)).first():
            conn.execute(update(events).where(where).values(**values))
        else:
            conn.execute(insert(events).values(chat_id=chat_id, message_id=message_id, **values))
    return True


def delete_event(chat_id: int, message_id: int) -> None:
    """Used when a message is edited so it no longer says check-in/out."""
    with engine.begin() as conn:
        conn.execute(delete(events).where(and_(events.c.chat_id == chat_id, events.c.message_id == message_id)))


def list_members(include_hidden: bool = False) -> List[dict]:
    q = select(members).order_by(members.c.name)
    if not include_hidden:
        q = q.where(members.c.hidden == False)  # noqa: E712
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(q)]


def get_member(user_id: int) -> Optional[dict]:
    with engine.connect() as conn:
        r = conn.execute(select(members).where(members.c.user_id == user_id)).first()
        return dict(r._mapping) if r else None


def set_hidden(user_id: int, hidden: bool) -> None:
    with engine.begin() as conn:
        conn.execute(update(members).where(members.c.user_id == user_id).values(hidden=hidden))


def events_between(start: date, end: date, user_id: Optional[int] = None) -> Dict[int, Dict[date, List[Event]]]:
    """Events grouped as {user_id: {date: [Event, ...]}} for start..end inclusive."""
    q = select(events).where(
        and_(events.c.work_date >= start.isoformat(), events.c.work_date <= end.isoformat())
    )
    if user_id is not None:
        q = q.where(events.c.user_id == user_id)
    out: Dict[int, Dict[date, List[Event]]] = {}
    with engine.connect() as conn:
        for r in conn.execute(q.order_by(events.c.event_ts)):
            d = date.fromisoformat(r.work_date)
            ev = Event(r.kind, datetime.fromtimestamp(r.event_ts, config.TZ), r.reported)
            out.setdefault(r.user_id, {}).setdefault(d, []).append(ev)
    return out


def raw_events(day: date) -> List[dict]:
    q = (
        select(events, members.c.name, members.c.username)
        .join(members, members.c.user_id == events.c.user_id)
        .where(events.c.work_date == day.isoformat())
        .order_by(events.c.event_ts)
    )
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(q)]


# ---------------------------------------------------------------- Nicknames

def clean_aliases(aliases: str) -> Optional[str]:
    parts = aliases.replace("،", ",").replace("፣", ",").split(",")
    return ", ".join(dict.fromkeys(a.strip() for a in parts if a.strip())) or None


def set_aliases(user_id: int, aliases: str, name: Optional[str] = None) -> None:
    values = {"aliases": clean_aliases(aliases)}
    if name and name.strip():
        values.update(name=name.strip()[:200], name_locked=True)
    with engine.begin() as conn:
        conn.execute(update(members).where(members.c.user_id == user_id).values(**values))


def set_roster(people: List[dict]) -> None:
    """Add or update staff: [{user_id, name, aliases}]. Names are locked and everyone listed is followed."""
    with engine.begin() as conn:
        for p in people:
            values = dict(name=p["name"], name_locked=True, hidden=False, aliases=clean_aliases(p.get("aliases", "")))
            if conn.execute(select(members.c.user_id).where(members.c.user_id == p["user_id"])).first():
                conn.execute(update(members).where(members.c.user_id == p["user_id"]).values(**values))
            else:
                conn.execute(insert(members).values(user_id=p["user_id"], username=None, **values))


def name_index() -> NameIndex:
    return NameIndex(list_members(include_hidden=True))


# ---------------------------------------------------------------- Leave

def add_leave(
    *,
    user_id: Optional[int],
    name_text: str,
    kind: str,
    start: date,
    days: float,
    part: Optional[str],
    source: str,
    text: str = "",
    chat_id: Optional[int] = None,
    message_id: Optional[int] = None,
    posted_by: Optional[int] = None,
    conn=None,
) -> None:
    covered = working_days(start, days)
    values = dict(
        user_id=user_id,
        name_text=name_text[:200],
        kind=kind,
        start_date=covered[0][0].isoformat(),
        end_date=covered[-1][0].isoformat(),
        days=days,
        part=part if days < 1 else None,
        source=source,
        chat_id=chat_id,
        message_id=message_id,
        posted_by=posted_by,
        text=text[:500],
        created_ts=int(datetime.now(config.TZ).timestamp()),
    )
    if conn is not None:
        conn.execute(insert(leaves).values(**values))
    else:
        with engine.begin() as c:
            c.execute(insert(leaves).values(**values))


def replace_message_leaves(chat_id: int, message_id: int, items: List[dict]) -> None:
    """Store the leave from one group message (replacing what an earlier version of it said)."""
    with engine.begin() as conn:
        conn.execute(delete(leaves).where(and_(leaves.c.chat_id == chat_id, leaves.c.message_id == message_id)))
        for it in items:
            add_leave(conn=conn, chat_id=chat_id, message_id=message_id, **it)


def delete_leave(leave_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(delete(leaves).where(leaves.c.id == leave_id))


def assign_leave(leave_id: int, user_id: int) -> Optional[str]:
    """Set who a leave is for. Returns the name as written, so it can be saved as a nickname."""
    with engine.begin() as conn:
        row = conn.execute(select(leaves.c.name_text).where(leaves.c.id == leave_id)).first()
        conn.execute(update(leaves).where(leaves.c.id == leave_id).values(user_id=user_id))
        return row.name_text if row else None


def rematch_pending() -> int:
    """Try again to match leave nobody has been assigned to (after nicknames change)."""
    idx = name_index()
    n = 0
    with engine.begin() as conn:
        for r in conn.execute(select(leaves.c.id, leaves.c.name_text).where(leaves.c.user_id.is_(None))).fetchall():
            uid = idx.find(r.name_text)
            if not uid:
                found = [u for u, _ in idx.resolve(r.name_text.split()) if u]
                uid = found[0] if len(found) == 1 else None
            if uid:
                conn.execute(update(leaves).where(leaves.c.id == r.id).values(user_id=uid))
                n += 1
    return n


def list_leaves(start: date, end: date, pending_only: bool = False) -> List[dict]:
    q = select(leaves, members.c.name, members.c.username).outerjoin(members, members.c.user_id == leaves.c.user_id)
    if pending_only:
        q = q.where(leaves.c.user_id.is_(None))
    else:
        q = q.where(and_(leaves.c.start_date <= end.isoformat(), leaves.c.end_date >= start.isoformat()))
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(q.order_by(leaves.c.start_date.desc(), leaves.c.id.desc()))]


def leaves_between(start: date, end: date, user_id: Optional[int] = None) -> Dict[int, Dict[date, LeaveDay]]:
    """Leave per person per day: {user_id: {date: LeaveDay}}. Overlapping leave adds up to a full day."""
    q = select(leaves).where(
        and_(
            leaves.c.user_id.is_not(None),
            leaves.c.start_date <= end.isoformat(),
            leaves.c.end_date >= start.isoformat(),
        )
    )
    if user_id is not None:
        q = q.where(leaves.c.user_id == user_id)
    out: Dict[int, Dict[date, LeaveDay]] = {}
    with engine.connect() as conn:
        for r in conn.execute(q.order_by(leaves.c.id)):
            for d, frac in working_days(date.fromisoformat(r.start_date), r.days):
                if not (start <= d <= end):
                    continue
                cur = out.setdefault(r.user_id, {}).get(d)
                if cur:
                    cur.fraction = min(1.0, cur.fraction + frac)
                    if cur.fraction >= 1:
                        cur.part = None
                else:
                    out[r.user_id][d] = LeaveDay(r.kind, frac, r.part if frac < 1 else None)
    return out


def pending_leave_count() -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(leaves).where(leaves.c.user_id.is_(None))).scalar() or 0


def ensure_member(user_id: int, name: str, username: Optional[str]) -> None:
    with engine.begin() as conn:
        upsert_member(conn, user_id, name, username)
