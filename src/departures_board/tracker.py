"""State, change detection and alert decisions. Pure: no network, notifier or UI imports.

Principle: alert on a change of state, never on state.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Optional

from .models import Service, Status
from .parser import normalise_notice

DELAYED_STATES = (Status.DELAYED, Status.DELAYED_UNKNOWN)
NOTICE_KEEP_S = 24 * 3600
DISRUPTION_WORDS = ("cancelled", "delayed", "disruption", "not running", "replacement bus")


@dataclass(frozen=True)
class ServiceSnapshot:
    service_id: str
    std: str                      # scheduled, HH:MM
    status: Status
    minutes_late: int             # 0 when on time or unknown
    platform: Optional[str]
    reason: Optional[str]
    place: str = ""               # extras the alert text needs
    operator: str = ""
    expected: str = ""


def snapshot_of(svc: Service) -> ServiceSnapshot:
    return ServiceSnapshot(svc.service_id, svc.scheduled, svc.status, svc.minutes_late,
                           svc.platform, svc.reason, svc.place, svc.operator_code or svc.operator,
                           svc.expected)


@dataclass(frozen=True)
class Change:
    kind: str                     # cancelled reinstated delayed recovered platform_change
    previous: Optional[ServiceSnapshot]
    current: ServiceSnapshot


def diff(previous, current, *, last_alerted=None, threshold=5, platform_alerts=True):
    """Decide whether `current` is an alertable change from `previous`. Rules, in order.

    Lateness is measured against `last_alerted` (the last snapshot that produced an alert), not the
    previous poll, so a train creeping 1 minute per poll still alerts once it has crept `threshold`.
    """
    delayed_alerted = last_alerted is not None and last_alerted.status in DELAYED_STATES
    baseline = last_alerted.minutes_late if last_alerted is not None else 0

    def lateness_alert():
        if current.status is Status.DELAYED:
            if last_alerted is not None and last_alerted.status is Status.DELAYED_UNKNOWN:
                return True       # a real estimate after "delayed, no estimate" is news
            return current.minutes_late - baseline >= threshold
        if current.status is Status.DELAYED_UNKNOWN:
            return not delayed_alerted
        return False

    if previous is None:          # first sight is not a change, unless the user hasn't been told yet
        if current.status is Status.CANCELLED:
            return Change("cancelled", None, current)
        if lateness_alert():
            return Change("delayed", None, current)
        return None
    if current.status is Status.CANCELLED:
        return Change("cancelled", previous, current) if previous.status is not Status.CANCELLED else None
    if previous.status is Status.CANCELLED:
        return Change("reinstated", previous, current)
    if lateness_alert():
        return Change("delayed", previous, current)
    if current.status is Status.ON_TIME and previous.status in DELAYED_STATES and delayed_alerted:
        return Change("recovered", previous, current)
    if (platform_alerts and previous.platform and current.platform
            and previous.platform != current.platform):
        return Change("platform_change", previous, current)
    return None


@dataclass
class TrackedService:
    latest: ServiceSnapshot
    last_alerted: Optional[ServiceSnapshot]
    first_seen: float
    last_seen: float


def _hhmm(s):
    try:
        h, m = s.split(":")
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return None


def minutes_until(std, ref: datetime):
    """Signed minutes from `ref` to a HH:MM time, wrapped to +-12 h so midnight works."""
    t = _hhmm(std)
    if t is None:
        return None
    return (t - (ref.hour * 60 + ref.minute) + 720) % 1440 - 720


def notice_hash(text):
    return hashlib.sha1(" ".join(text.lower().split()).encode("utf-8")).hexdigest()


def is_muted_engineering(text):
    low = text.lower()
    return "engineering work" in low and not any(w in low for w in DISRUPTION_WORDS)


class TrainTracker:
    def __init__(self, threshold=5, forget_after_min=30, lookahead_min=90,
                 platform_alerts=True, mute_engineering=True):
        self.threshold = threshold
        self.forget_after_s = forget_after_min * 60
        self.lookahead_min = lookahead_min
        self.platform_alerts = platform_alerts
        self.mute_engineering = mute_engineering
        self.tracked: dict[str, TrackedService] = {}
        self.seen_notices: dict[str, float] = {}
        self.briefing_date: Optional[str] = None     # ISO date the daily briefing last went out

    # --- services ------------------------------------------------------
    def update(self, services, now: float, ref: Optional[datetime] = None):
        """Apply one successful poll. Returns the list of Change to alert on, in board order."""
        changes = []
        on_board = set()
        for svc in services:
            if ref is not None:
                m = minutes_until(svc.scheduled, ref)
                if m is not None and m > self.lookahead_min:
                    continue
            snap = snapshot_of(svc)
            on_board.add(snap.service_id)
            t = self.tracked.get(snap.service_id)
            ch = diff(t.latest if t else None, snap,
                      last_alerted=t.last_alerted if t else None,
                      threshold=self.threshold, platform_alerts=self.platform_alerts)
            if t is None:
                t = self.tracked[snap.service_id] = TrackedService(snap, None, now, now)
            t.latest, t.last_seen = snap, now
            if ch is not None:
                t.last_alerted = snap
                changes.append(ch)
        for sid in [k for k, t in self.tracked.items()
                    if k not in on_board and now - t.last_seen > self.forget_after_s]:
            del self.tracked[sid]     # gone for good: forget silently
        return changes

    # A failed poll deliberately has no method: tracked state and last-seen times are left alone.

    # --- notices -------------------------------------------------------
    def new_notices(self, notices, now: float):
        """Notices not alerted before (by normalised text hash) and not muted engineering-only."""
        self.seen_notices = {h: t for h, t in self.seen_notices.items() if now - t < NOTICE_KEEP_S}
        out = []
        for n in notices:
            text = normalise_notice(n.text)
            h = notice_hash(text)
            if not text or h in self.seen_notices:
                continue
            self.seen_notices[h] = now
            if self.mute_engineering and is_muted_engineering(text):
                continue
            out.append(text)
        return out

    # --- persistence ---------------------------------------------------
    def to_state(self):
        def snap(s):
            if s is None:
                return None
            d = asdict(s)
            d["status"] = s.status.name
            return d
        return {"tracked": {k: {"latest": snap(t.latest), "last_alerted": snap(t.last_alerted),
                                "first_seen": t.first_seen, "last_seen": t.last_seen}
                            for k, t in self.tracked.items()},
                "notices": self.seen_notices, "briefing_date": self.briefing_date}

    def load_state(self, state):
        def snap(d):
            if not d:
                return None
            d = dict(d)
            d["status"] = Status[d["status"]]
            return ServiceSnapshot(**d)
        try:
            tracked = {k: TrackedService(snap(v["latest"]), snap(v.get("last_alerted")),
                                         float(v["first_seen"]), float(v["last_seen"]))
                       for k, v in state.get("tracked", {}).items()}
            notices = {str(k): float(v) for k, v in state.get("notices", {}).items()}
        except (KeyError, TypeError, ValueError, AttributeError):
            return False              # a damaged state file just means starting fresh
        self.tracked, self.seen_notices = tracked, notices
        self.briefing_date = state.get("briefing_date")
        return True
