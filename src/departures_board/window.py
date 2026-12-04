"""The watch window: which days and times background alerts may poll. Pure functions."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def to_minutes(hhmm):
    m = _HHMM.match(str(hhmm).strip())
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def parse_range(text):
    """'06:30-09:30' -> ['06:30', '09:30']; blank -> []."""
    text = (text or "").strip()
    if not text:
        return []
    parts = [p.strip() for p in re.split(r"[-,]", text) if p.strip()]
    return parts


def format_range(rng):
    return "-".join(rng) if rng else ""


def validate_range(name, rng):
    """Error strings for one [start, end] pair; [] is allowed (no such window)."""
    if not rng:
        return []
    if len(rng) != 2 or to_minutes(rng[0]) is None or to_minutes(rng[1]) is None:
        return [f"{name} window must be two HH:MM times (got {rng!r})."]
    if to_minutes(rng[0]) >= to_minutes(rng[1]):
        return [f"{name} window must start before it ends (got {rng[0]}-{rng[1]})."]
    return []


def briefing_due(now: datetime, time_str, days, last_sent, grace_min=120):
    """True once per day: on a watch day, from `time_str` until `grace_min` later, if not sent today.

    The grace stops a stale "this morning" summary appearing hours late (e.g. app started at noon).
    """
    if not time_str or to_minutes(time_str) is None:
        return False
    if DAYS[now.weekday()] not in [d.lower()[:3] for d in days]:
        return False
    if last_sent == now.date().isoformat():
        return False
    t, cur = to_minutes(time_str), now.hour * 60 + now.minute
    return t <= cur < t + grace_min


@dataclass
class WatchWindow:
    days: list = field(default_factory=lambda: DAYS[:5])
    ranges: list = field(default_factory=list)       # [(start_min, end_min), ...]

    @classmethod
    def from_config(cls, days, *ranges):
        r = [(to_minutes(x[0]), to_minutes(x[1])) for x in ranges if x and len(x) == 2
             and to_minutes(x[0]) is not None and to_minutes(x[1]) is not None]
        return cls([d.lower()[:3] for d in days], sorted(r))

    def is_open(self, dt: datetime):
        if DAYS[dt.weekday()] not in self.days:
            return False
        m = dt.hour * 60 + dt.minute
        return any(a <= m < b for a, b in self.ranges)

    def next_open(self, dt: datetime):
        """The next moment polling may resume (dt itself if already open), or None if never."""
        if not self.ranges or not self.days:
            return None
        if self.is_open(dt):
            return dt
        for add in range(0, 8):
            day = (dt + timedelta(days=add)).replace(hour=0, minute=0, second=0, microsecond=0)
            if DAYS[day.weekday()] not in self.days:
                continue
            for a, _ in self.ranges:
                cand = day + timedelta(minutes=a)
                if cand > dt:
                    return cand
        return None

    def describe_next(self, dt: datetime):
        nxt = self.next_open(dt)
        if nxt is None:
            return "Trains: no watch window set"
        return f"Trains: next check {nxt:%H:%M} {DAYS[nxt.weekday()].title()}"
