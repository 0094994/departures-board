"""Turns a Change (or a notice) into the shared Alert. Pure: no notifier or UI imports."""
from __future__ import annotations

from datetime import datetime

from .alert import Alert
from .models import Status
from .tracker import Change, ServiceSnapshot, notice_hash

DEFAULT_URL_TEMPLATE = ("https://www.realtimetrains.co.uk/search/detailed/"
                        "gb-nr:{home_crs}/{date}/{time_from}-{time_to}")


def _title(s: ServiceSnapshot):
    return f"{s.std} to {s.place or '?'}"


def _status_phrase(s: ServiceSnapshot):
    if s.status is Status.ON_TIME:
        return "on time"
    if s.status is Status.CANCELLED:
        return "cancelled"
    if s.status is Status.DELAYED:
        return f"{s.minutes_late} min late"
    if s.status is Status.DELAYED_UNKNOWN:
        return "delayed"
    return "status unknown"


def _plat(p):
    return f"platform {p}" if p else "no platform yet"


def board_url(template, home_crs, std, now: datetime):
    """Realtime Trains board for a window around the service: 10 min before to 30 min after."""
    try:
        h, m = (int(x) for x in std.split(":"))
        centre = h * 60 + m
    except (ValueError, AttributeError):
        centre = now.hour * 60 + now.minute
    lo, hi = max(0, centre - 10), min(23 * 60 + 59, centre + 30)
    try:
        return template.format(home_crs=home_crs, date=now.strftime("%Y-%m-%d"),
                               time_from=f"{lo // 60:02d}{lo % 60:02d}",
                               time_to=f"{hi // 60:02d}{hi % 60:02d}")
    except (KeyError, IndexError, ValueError):
        return DEFAULT_URL_TEMPLATE.format(home_crs=home_crs, date=now.strftime("%Y-%m-%d"),
                                           time_from=f"{lo // 60:02d}{lo % 60:02d}",
                                           time_to=f"{hi // 60:02d}{hi % 60:02d}")


def build_alert(change: Change, *, home_crs, now: datetime, url_template=DEFAULT_URL_TEMPLATE,
                next_service: ServiceSnapshot = None) -> Alert:
    cur, prev = change.current, change.previous
    base = _title(cur)
    plat_changed = bool(prev and prev.platform and cur.platform and prev.platform != cur.platform)
    parts = []
    if change.kind == "delayed":
        title = f"{base} now {_status_phrase(cur)}"
        if prev is not None:
            parts.append(f"was {_status_phrase(prev)}.")
        if plat_changed:
            parts.append(f"Platform {prev.platform} to {cur.platform}.")
        elif cur.platform:
            parts.append(f"Platform {cur.platform}.")
        if cur.reason:
            parts.append(f"Reason: {cur.reason}")
    elif change.kind == "cancelled":
        title = f"{base} cancelled"
        if cur.reason:
            parts.append(f"Reason: {cur.reason}.")
        if next_service is not None:
            parts.append(f"Next: {next_service.std} ({_status_phrase(next_service)})")
    elif change.kind == "reinstated":
        title = f"{base} reinstated"
        parts.append(f"Expected {cur.expected or cur.std}, {_plat(cur.platform)}")
    elif change.kind == "recovered":
        title = f"{base} back on time"
        parts.append(f"was {_status_phrase(prev)}")
    elif change.kind == "platform_change":
        title = f"{base}: platform {prev.platform} to {cur.platform}"
        parts.append(f"Now {_status_phrase(cur)}")
    else:
        raise ValueError(f"unknown change kind {change.kind!r}")
    # the key is stable per change so the missed-alert list can dedupe: service + kind + new state
    key = f"{cur.service_id}:{change.kind}:{cur.status.name}:{cur.minutes_late}:{cur.platform}"
    return Alert(title=title, body=" ".join(parts), url=board_url(url_template, home_crs, cur.std, now),
                 source="trains", key=key)


def _briefing_line(s):
    if s.status is Status.CANCELLED:
        return f"{s.scheduled} cancelled"
    if s.status is Status.DELAYED:
        what = f"{s.minutes_late} late"
    elif s.status is Status.DELAYED_UNKNOWN:
        what = "delayed"
    elif s.status is Status.ON_TIME:
        what = "on time"
    else:
        what = "status unknown"
    plat = f" P{s.platform}" if s.platform else ""
    return f"{s.scheduled} {what}{plat}"


def build_briefing(services, *, home_name, dest_name, now: datetime, lookahead_min=90,
                   home_crs="", url_template=DEFAULT_URL_TEMPLATE):
    """One notification summarising the next three services, even if nothing has changed."""
    part = "this morning" if now.hour < 12 else "today"
    title = (f"Trains to {dest_name} {part}" if dest_name else f"Trains from {home_name} {part}")
    nxt = list(services)[:3]
    body = ("\n".join(_briefing_line(s) for s in nxt) if nxt
            else f"No services in the next {lookahead_min:g} minutes.")
    first = nxt[0].scheduled if nxt else now.strftime("%H:%M")
    return Alert(title=title, body=body, url=board_url(url_template, home_crs, first, now),
                 source="trains", key="briefing:" + now.date().isoformat())


def build_notice_alert(text, *, home_name, home_crs, now: datetime, url_template=DEFAULT_URL_TEMPLATE):
    return Alert(title=f"Disruption at {home_name or home_crs}", body=text[:200],
                 url=board_url(url_template, home_crs, now.strftime("%H:%M"), now),
                 source="trains", key="notice:" + notice_hash(text))
