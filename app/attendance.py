"""Work out each member's day from their raw check-in / check-out events."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import List, Optional, Tuple

from . import config


@dataclass
class Event:
    kind: str  # "in" / "out"
    at: datetime  # local, timezone-aware
    reported: bool = False


@dataclass
class LeaveDay:
    kind: str  # leave / rest / outside
    fraction: float  # 0.5 or 1
    part: Optional[str] = None  # am / pm for a half day


@dataclass
class Day:
    work_date: date
    # (start, end) sessions at work. start is None if they checked out without checking in;
    # end is None while still at work.
    intervals: List[Tuple[Optional[datetime], Optional[datetime]]] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)
    worked: timedelta = timedelta()
    status: str = ""  # only for today: in / lunch / left / absent / leave
    leave: Optional[LeaveDay] = None

    @property
    def full_leave(self) -> bool:
        return bool(self.leave and self.leave.fraction >= 1)

    @property
    def absent(self) -> bool:
        """Not at work and not excused by leave."""
        return not self.intervals and not self.leave

    @property
    def present(self) -> bool:
        return bool(self.intervals)

    @property
    def arrival(self) -> Optional[datetime]:
        return self.intervals[0][0] if self.intervals else None

    @property
    def departure(self) -> Optional[datetime]:
        return self.intervals[-1][1] if self.intervals else None

    @property
    def breaks(self) -> List[Tuple[datetime, datetime]]:
        out = []
        for (_, end), (start, _) in zip(self.intervals, self.intervals[1:]):
            if end is not None:
                out.append((end, start))
        return out

    @property
    def lunch(self) -> Optional[Tuple[datetime, Optional[datetime]]]:
        """The first break that starts inside the lunch window (back may be None if still out)."""
        for b in self.breaks:
            if in_lunch_window(b[0]):
                return b
        # Checked out at midday and has not come back yet (today only).
        if self.status == "lunch" and self.departure:
            return (self.departure, None)
        return None

    @property
    def late(self) -> bool:
        if not self.arrival:
            return False
        # Leave covering the morning (a full day, a morning, or an unspecified half day) excuses arriving late.
        if self.leave and (self.leave.fraction >= 1 or self.leave.part != "pm"):
            return False
        start = datetime.combine(self.work_date, config.WORK_START, tzinfo=config.TZ)
        return self.arrival > start + timedelta(minutes=config.LATE_GRACE_MINUTES)

    @property
    def late_by(self) -> timedelta:
        if not self.late:
            return timedelta()
        start = datetime.combine(self.work_date, config.WORK_START, tzinfo=config.TZ)
        return self.arrival - start


def in_lunch_window(t: datetime) -> bool:
    return config.LUNCH_WINDOW_START <= t.timetz().replace(tzinfo=None) <= config.LUNCH_WINDOW_END


def build_day(
    work_date: date, events: List[Event], now: Optional[datetime] = None, leave: Optional[LeaveDay] = None
) -> Day:
    """Pair check-ins with check-outs.

    Duplicate check-ins are ignored (the first one counts); a duplicate
    check-out moves the end of the last session to the later time.
    """
    now = now or datetime.now(config.TZ)
    is_today = work_date == now.date()
    day = Day(work_date, leave=leave)
    start: Optional[datetime] = None
    for e in sorted(events, key=lambda e: e.at):
        if e.kind == "in":
            if start is None:
                start = e.at
        else:
            if start is not None:
                day.intervals.append((start, e.at))
                start = None
            elif day.intervals:
                day.intervals[-1] = (day.intervals[-1][0], e.at)
            else:
                # Checked out without a check-in that day (e.g. the morning message was
                # missed). They were clearly at work, so keep the session with an
                # unknown start: it still counts as present and as a lunch break.
                day.flags.append("no check-in")
                day.intervals.append((None, e.at))
    if start is not None:
        day.intervals.append((start, None))

    for s, e in day.intervals:
        if s is None:  # unknown start: can't count those hours
            continue
        if e is not None:
            day.worked += e - s
        elif is_today:
            day.worked += max(now - s, timedelta())
    if day.intervals and day.intervals[-1][1] is None and not is_today:
        day.flags.append("no check-out")

    if day.intervals and day.intervals[-1][1] is None and not is_today and day.leave and day.leave.part == "pm":
        # Afternoon off: not checking out at lunch isn't a mistake worth flagging.
        day.flags.remove("no check-out")

    if is_today:
        if not day.intervals:
            day.status = "leave" if day.leave else "absent"
        elif day.intervals[-1][1] is None:
            day.status = "in"
        elif in_lunch_window(day.intervals[-1][1]) and now.timetz().replace(tzinfo=None) <= config.LUNCH_WINDOW_END:
            day.status = "lunch"
        else:
            day.status = "left"
    return day


def fmt_time(t: Optional[datetime]) -> str:
    return t.strftime("%I:%M %p").lstrip("0") if t else ""


def fmt_duration(d: timedelta) -> str:
    mins = int(d.total_seconds() // 60)
    if mins <= 0:
        return ""
    return f"{mins // 60}h {mins % 60:02d}m"
