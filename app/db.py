"""Database tables and queries (works with Postgres in production and SQLite locally)."""
from datetime import date, datetime
from typing import Dict, List, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    and_,
    create_engine,
    delete,
    insert,
    select,
    update,
)

from . import config
from .attendance import Event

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


def init() -> None:
    """Create missing tables. Uses the direct (unpooled) connection when there is one."""
    if config.DATABASE_URL_UNPOOLED:
        direct = _make_engine(config.DATABASE_URL_UNPOOLED)
        try:
            metadata.create_all(direct)
        finally:
            direct.dispose()
    else:
        metadata.create_all(engine)


def upsert_member(conn, user_id: int, name: str, username: Optional[str]) -> None:
    row = conn.execute(select(members.c.user_id).where(members.c.user_id == user_id)).first()
    if row:
        values = {"name": name}
        if username:  # the history import has no usernames: don't erase a known one
            values["username"] = username
        conn.execute(update(members).where(members.c.user_id == user_id).values(**values))
    else:
        conn.execute(insert(members).values(user_id=user_id, name=name, username=username, hidden=False))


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
